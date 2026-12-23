"""Monthly commission drafts and immutable closing snapshots. No daily cash writes."""
import ast
import calendar
import copy
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import io
import json
import re
import unicodedata
import zipfile
from html import escape

COLUMNS = {'B':'저단가운임','C':'고단가운임','D':'집하수량','E':'집하수수료','F':'추가수수료',
 'G':'재정산','H':'집하총수수료','I':'반품집하수량','J':'반품집하수수료','K':'배송수량','L':'배송수수료',
 'M':'반품배송수량','N':'반품배송수수료','O':'거래처수량','P':'거래처수수료','Q':'총지급수수료',
 'R':'미입금액','S':'송장비','T':'클레임','U':'등록비','V':'배번호관리비','W':'기타','X':'미출발패널티','Y':'공동클레임',
 'Z':'공제합계','AA':'실수령액'}
CALCULATED = ('E','H','J','L','N','Q','S','Z','AA')


def month_end(period):
    y,m=map(int,period.split('-'))
    return date(y,m,calendar.monthrange(y,m)[1]).isoformat()


def signature(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def validate_number(value):
    if value is None: return 0
    if isinstance(value,bool): raise ValueError('숫자만 입력하세요.')
    try: n=Decimal(str(value))
    except Exception: raise ValueError('숫자만 입력하세요.') from None
    if not n.is_finite() or abs(n)>9_000_000_000_000_000: raise ValueError('입력 금액 범위를 확인하세요.')
    return int(n) if n==n.to_integral_value() else float(n)


def evaluate(doc):
    cells=doc['cells']; cache={}; visiting=set()
    def read(address):
        if address in cache:return cache[address]
        if address in visiting:raise ValueError('순환 수식이 있습니다: '+address)
        if not re.fullmatch(r'[A-Z]{1,2}[1-9][0-9]{0,2}',address):raise ValueError('지원하지 않는 참조입니다.')
        visiting.add(address); raw=cells.get(address,0)
        if isinstance(raw,str) and raw.startswith('='):
            text=raw[1:].replace('$','')
            def expand(match):
                from openpyxl.utils.cell import range_boundaries, get_column_letter
                c1,r1,c2,r2=range_boundaries(match.group())
                if (c2-c1+1)*(r2-r1+1)>500:raise ValueError('수식 범위가 너무 큽니다.')
                return '['+','.join(f'{get_column_letter(c)}{r}' for r in range(r1,r2+1) for c in range(c1,c2+1))+']'
            text=re.sub(r'[A-Z]{1,2}\d{1,3}:[A-Z]{1,2}\d{1,3}',expand,text)
            try: result=visit(ast.parse(text,mode='eval').body)
            except (SyntaxError,TypeError,ZeroDivisionError,RecursionError):raise ValueError('지원하지 않거나 잘못된 수식: '+address) from None
        else:result=Decimal(str(validate_number(raw)))
        visiting.remove(address);cache[address]=result;return result
    def visit(node):
        if isinstance(node,ast.Constant) and type(node.value) in (int,float):return Decimal(str(node.value))
        if isinstance(node,ast.Name):return read(node.id)
        if isinstance(node,ast.List):return [visit(x) for x in node.elts]
        if isinstance(node,ast.UnaryOp) and isinstance(node.op,(ast.UAdd,ast.USub)):
            n=visit(node.operand);return n if isinstance(node.op,ast.UAdd) else -n
        if isinstance(node,ast.BinOp) and isinstance(node.op,(ast.Add,ast.Sub,ast.Mult,ast.Div)):
            a,b=visit(node.left),visit(node.right)
            if isinstance(node.op,ast.Add):return a+b
            if isinstance(node.op,ast.Sub):return a-b
            if isinstance(node.op,ast.Mult):return a*b
            return a/b
        if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and not node.keywords:
            args=[visit(x) for x in node.args]
            if node.func.id=='SUM':return sum((sum(x) if isinstance(x,list) else x for x in args),Decimal(0))
            if node.func.id=='ROUND' and len(args)==2 and args[1]==int(args[1]) and -6<=args[1]<=6:
                return args[0].quantize(Decimal(1).scaleb(-int(args[1])),rounding=ROUND_HALF_UP)
        raise ValueError('지원하지 않는 수식입니다. 사칙연산·SUM·ROUND만 지원합니다.')
    result=[]
    for person in doc['people']:
        row={'성명':person['name'],'EM번호':person.get('em','')}
        for col,label in COLUMNS.items():
            value=read(f"{col}{person['row']}")
            row[label]=validate_number(value)
        result.append(row)
    return result


def new_document(branch,period,staff):
    cells={'B3':.16,'C3':.24,'I3':750,'L3':750,'M3':200};people=[]
    for r,(em,name) in enumerate(sorted(staff.items(),key=lambda p:(p[1],p[0])),4):
        people.append({'row':r,'name':name,'em':em})
        for col in COLUMNS:cells[f'{col}{r}']=0
        formulas={'E':f'ROUND(B{r}*$B$3+C{r}*$C$3,-1)','H':f'ROUND(E{r}+F{r}+G{r},-1)',
         'J':f'I{r}*$I$3','L':f'K{r}*$L$3','N':f'M{r}*$M$3','Q':f'ROUND(H{r}+J{r}+L{r}+N{r}+P{r},-1)',
         'S':f'(D{r}+I{r})*70','Z':f'SUM(R{r}:Y{r})','AA':f'ROUND(Q{r}-Z{r},-1)'}
        cells.update({f'{col}{r}':'='+formula for col,formula in formulas.items()})
    doc = {'version':1,'branch':branch,'period':period,'cells':cells,'people':people,'formulas':{k:v for k,v in cells.items() if isinstance(v,str)},'revision':0}
    from monthly_grid import apply_original_template
    return apply_original_template(doc,new=True)


def import_workbook(blob,filename,branch,period,staff):
    from openpyxl import load_workbook
    if len(blob)>10*1024*1024:raise ValueError('파일 크기는 10MB 이하여야 합니다.')
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        if sum(x.file_size for x in z.infolist())>30*1024*1024:raise ValueError('압축 해제 크기가 너무 큽니다.')
    book=load_workbook(io.BytesIO(blob),data_only=False,read_only=True,keep_links=False)
    cached=load_workbook(io.BytesIO(blob),data_only=True,read_only=True,keep_links=False)
    try:
        if '정산총괄' not in book.sheetnames:raise ValueError('정산총괄 시트가 필요합니다.')
        name=unicodedata.normalize('NFC',filename)
        if branch not in name:raise ValueError('파일명에 선택한 지점명('+branch+')을 넣어주세요.')
        y,m=map(int,period.split('-'));sheet=book['정산총괄']; values=cached['정산총괄']
        if str(sheet['A1'].value).strip()!=f'{m}월' or str(y) not in name:raise ValueError('선택한 연도·월과 엑셀의 정산 월을 확인하세요.')
        if sheet.max_row>300 or sheet.max_column>60:raise ValueError('정산총괄 시트 크기를 확인하세요.')
        by_name={}
        for em,nm in staff.items():by_name.setdefault(nm,[]).append(em)
        doc=new_document(branch,period,{})
        for address in ('B3','C3','I3','L3','M3'):doc['cells'][address]=validate_number(values[address].value)
        seen=set()
        for r in range(4,sheet.max_row+1):
            nm=sheet.cell(r,1).value
            if not isinstance(nm,str) or not nm.strip() or nm.strip() in ('합계','총합계'):continue
            nm=nm.strip()
            if nm in seen:raise ValueError('중복 성명이 있습니다: '+nm)
            seen.add(nm);ids=by_name.get(nm,[])
            doc['people'].append({'row':r,'name':nm,'em':ids[0] if len(ids)==1 else ''})
            for col in COLUMNS:
                addr=f'{col}{r}'; v=sheet[addr].value
                doc['cells'][addr]=v if isinstance(v,str) and v.startswith('=') else validate_number(v)
        if not doc['people']:raise ValueError('담당자 행을 찾지 못했습니다.')
        doc['formulas']={k:v for k,v in doc['cells'].items() if isinstance(v,str) and v.startswith('=')}
        output=evaluate(doc)
        for person,row in zip(doc['people'],output):
            for col in CALCULATED:
                addr=f"{col}{person['row']}"; old=values[addr].value
                if old is not None and abs(Decimal(str(row[COLUMNS[col]]))-Decimal(str(validate_number(old))))>Decimal('.01'):
                    raise ValueError(f'{person["name"]} {COLUMNS[col]} 수식 결과가 원본과 다릅니다. 엑셀에서 다시 계산·저장 후 올려주세요.')
        doc['source_filename']=name
        return doc
    finally:book.close();cached.close()


def link_balances(doc,summary):
    by_em={r['EM번호']:int(r['누적 잔액']) for r in summary}; result=copy.deepcopy(doc)
    ids=[p.get('em') for p in doc['people']]
    if any(not x for x in ids) or len(ids)!=len(set(ids)):raise ValueError('모든 담당자의 EM번호를 중복 없이 연결하세요.')
    missing=[r['성명'] for r in summary if r['누적 잔액'] and r['EM번호'] not in ids]
    if missing:raise ValueError('미입금·초과입금이 있는 직원이 총괄에 없습니다: '+', '.join(missing))
    result['cash_balances']={em:by_em.get(em,0) for em in ids}
    for p in result['people']:result['cells'][f"R{p['row']}"]=by_em.get(p['em'],0)
    result['cash_signature']=signature(summary)
    return result


def finalization_errors(doc,summary):
    errors=[]
    try:linked=link_balances(doc,summary)
    except ValueError as exc:return [str(exc)]
    if doc.get('cash_signature')!=linked['cash_signature']:errors.append('월말 잔액이 변경됐거나 아직 연결되지 않았습니다. 월말 잔액 불러오기를 실행하세요.')
    for person,row in zip(doc['people'],evaluate(doc)):
        if row['미입금액']!=linked['cash_balances'][person['em']]:errors.append(person['name']+' 미입금액이 일일정산 잔액과 다릅니다.')
        if row['실수령액']<0:errors.append(person['name']+' 수수료가 공제액보다 부족합니다. 부족분을 정리한 후 확정하세요.')
        # Closing must deduct/return the signed balance exactly, without overrides erasing it.
        r=person['row'];before=copy.deepcopy(doc);before['cells'][f'R{r}']=0
        base=evaluate(before)[doc['people'].index(person)]
        if row['공제합계']-base['공제합계']!=row['미입금액'] or row['총지급수수료']!=base['총지급수수료']:
            errors.append(person['name']+' 미입금 공제 계산식을 확인하세요.')
        if row['실수령액']!=validate_number(Decimal(str(row['총지급수수료']-row['공제합계'])).quantize(Decimal('1E1'),rounding=ROUND_HALF_UP)):
            errors.append(person['name']+' 실수령액 계산식을 확인하세요.')
    return errors


def adjusted_openings(openings,documents,start):
    result=copy.deepcopy(openings)
    for doc in documents:
        if doc.get('status')!='확정' or doc['period']>=start[:7]:continue
        end=month_end(doc['period'])
        for person in doc['people']:
            em=person['em'];opening=result.setdefault(em,{'성명':person['name'],'잔액':0,'날짜':'','사용여부':False})
            if opening.get('날짜') and end<opening['날짜']:continue
            opening['잔액']-=doc['cash_balances'][em]
    return result


def statements_html(doc,selected=None):
    rows=evaluate(doc); pages=[]
    for row in rows:
        if selected is not None and row['EM번호'] not in selected:continue
        copies=[]
        for copy_label in ('집배점 보관용','담당자 전달용'):
            sales=[('일반집하','집하수량','집하총수수료'),('반품집하','반품집하수량','반품집하수수료'),('배송','배송수량','배송수수료'),('반품배송','반품배송수량','반품배송수수료'),('거래처','거래처수량','거래처수수료')]
            left=''.join(f'<tr><td>{label}</td><td>{row[count]:,}</td><td>{row[amount]:,}</td></tr>' for label,count,amount in sales)
            right=''.join(f'<tr><td>{label}</td><td>{row[label]:,}</td></tr>' for label in ('미입금액','송장비','클레임','등록비','배번호관리비','기타','미출발패널티','공동클레임'))
            copies.append(f'<section><header><h2>{escape(row["성명"])} 님</h2><span>{copy_label}</span></header><p>{escape(doc["branch"])} 집배점 · {doc["period"]} 수수료명세서 · {"확정" if doc.get("status")=="확정" else "미확정"}</p><div class="split"><table><thead><tr><th>집·배송 수수료</th><th>수량</th><th>금액</th></tr></thead><tbody>{left}</tbody></table><table><thead><tr><th>공제내역</th><th>금액</th></tr></thead><tbody>{right}</tbody></table></div><footer><span>수수료합계 <b>{row["총지급수수료"]:,}</b></span><span>공제합계 <b>{row["공제합계"]:,}</b></span><strong>실수령액 {row["실수령액"]:,}</strong></footer><small>미입금액: 해당 월 말일 기준 누적잔액. 음수는 초과입금 반환액입니다. 추가수수료 {row["추가수수료"]:,}은 일반집하 수수료에 포함됩니다.</small></section>')
        pages.append('<article>'+copies[0]+'<div class="cut">절취선</div>'+copies[1]+'</article>')
    return '''<!doctype html><html lang="ko"><meta charset="utf-8"><title>수수료명세서</title><style>
*{box-sizing:border-box}body{font:14px/1.5 system-ui,sans-serif;color:#243e35;background:#f6f8f6;margin:0}button{padding:10px 20px;cursor:pointer}nav{text-align:right;padding:12px}article{width:190mm;margin:12px auto;background:white;padding:5mm;page-break-after:always}article:last-child{page-break-after:auto}section{height:125mm;padding:5mm;border:1px solid #d8e2dc}header{display:flex;justify-content:space-between;align-items:center}h2{font-size:21px;margin:0}p{margin:6px 0 14px}.split{display:grid;grid-template-columns:1fr 1fr;gap:14px}table{border-collapse:collapse;width:100%;font-size:12px}th{background:#edf3ef}td,th{border:1px solid #dce5df;padding:5px;text-align:center}td:last-child{text-align:right}footer{display:flex;justify-content:space-between;gap:8px;margin:14px 0;padding:10px 0;border-top:1px solid #dce5df}footer strong{font-size:17px}small{font-size:10px}.cut{height:14mm;display:flex;align-items:center;justify-content:center;color:#9aa79f;border-bottom:1px dashed #ccc;margin-bottom:4mm}
@page{size:A4 portrait;margin:10mm}@media print{nav{display:none}body{background:white}article{margin:0;padding:0;width:190mm}section{height:124mm}.cut{height:13mm}}
</style><nav><button onclick="window.print()">인쇄 · PDF 저장</button></nav>'''+''.join(pages)+'</html>'
