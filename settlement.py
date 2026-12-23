"""표준 라이브러리만 사용하는 원본 XLSX 읽기 및 일일 현금정산 검증 로직."""
from __future__ import annotations
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from io import BytesIO
import re
import zipfile
from xml.etree import ElementTree as ET

NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}

class FormatError(ValueError):
    pass


def read_xlsx(source):
    """현재 제공된 시스템 출력 양식의 첫 번째 워크시트를 읽는다."""
    blob = source if isinstance(source, bytes) else source.read()
    if len(blob) > 10_000_000:
        raise FormatError('엑셀 파일 크기가 10MB를 초과합니다.')
    try:
        z = zipfile.ZipFile(BytesIO(blob))
        if len(z.namelist()) > 300 or sum(x.file_size for x in z.infolist()) > 30_000_000:
            raise FormatError('압축 해제 크기가 너무 큽니다.')
        sheets = sorted((x for x in z.namelist() if re.fullmatch(r'xl/worksheets/sheet\d+\.xml', x)), key=lambda x: int(re.search(r'sheet(\d+)', x).group(1)))
        if not sheets:
            raise FormatError('엑셀 워크시트를 찾을 수 없습니다.')
        strings = []
        if 'xl/sharedStrings.xml' in z.namelist():
            root = ET.fromstring(z.read('xl/sharedStrings.xml'))
            strings = [''.join(t.text or '' for t in si.findall('.//m:t', NS)) for si in root.findall('m:si', NS)]
        root = ET.fromstring(z.read(sheets[0]))
        result=[]
        for row in root.findall('.//m:sheetData/m:row', NS):
            cells={}
            for c in row.findall('m:c', NS):
                col = re.match(r'[A-Z]+', c.get('r',''))
                if not col: continue
                if c.find('m:f', NS) is not None:
                    raise FormatError('수식이 포함된 파일은 지원하지 않습니다. 원본 출력 파일을 선택하세요.')
                v = c.find('m:v', NS)
                inline = c.find('m:is',NS)
                val = v.text if v is not None else None
                if c.get('t') == 's' and val is not None:
                    val = strings[int(val)]
                elif inline is not None:
                    val = ''.join(t.text or '' for t in inline.findall('.//m:t',NS))
                cells[col.group(0)] = val if val is not None else ''
            result.append(cells)
        return result
    except (zipfile.BadZipFile, KeyError, ET.ParseError, IndexError) as exc:
        raise FormatError('올바른 xlsx 파일이 아니거나 내용이 손상되었습니다.') from exc


def money(value, label):
    try:
        if value is None or str(value).strip() == '': raise ValueError()
        value = Decimal(str(value).replace(',','').replace('₩','').strip())
        if not value.is_finite() or value != value.to_integral_value(): raise ValueError()
        return int(value)
    except (ValueError, InvalidOperation, OverflowError):
        raise FormatError(f'{label}: 숫자로 읽을 수 없습니다: {value!r}')


def parse_em(value, row):
    value = (value or '').strip()
    bits = [x.strip() for x in re.split(r'\r?\n', value) if x.strip()]
    if len(bits) < 2 or not re.fullmatch(r'\d{5,12}', bits[-1]):
        raise FormatError(f'{row}행 E/M에 이름과 직원번호가 없습니다: {value!r}')
    return ' '.join(bits[:-1]), bits[-1]


def empty_detail_xlsx():
    """Explicit no-transactions input, still checked against the receipt summary."""
    output = BytesIO()
    xml = '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>E/M</t></is></c><c r="B1" t="inlineStr"><is><t>건수</t></is></c><c r="C1" t="inlineStr"><is><t>금액</t></is></c></row></sheetData></worksheet>'
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr(zipfile.ZipInfo('xl/worksheets/sheet1.xml'), xml)
    return output.getvalue()


def parse_detail(blob, kind):
    rows=read_xlsx(blob)
    if not rows or [rows[0].get(c,'').strip() for c in ('A','B','C')] != ['E/M','건수','금액']:
        raise FormatError(f'{kind} 파일의 헤더는 E/M | 건수 | 금액이어야 합니다.')
    employees={}; reported=None
    for i,row in enumerate(rows[1:],2):
        name=(row.get('A') or '').strip()
        if not name:
            if any(money(row.get(c), f'{kind} {i}행') != 0 for c in ('B','C') if str(row.get(c,'') or '').strip()):
                raise FormatError(f'{kind}: 직원 없는 금액 행이 있습니다.')
            continue
        if name=='합계':
            if reported is not None: raise FormatError(f'{kind}: 합계 행 중복')
            reported=(money(row.get('B'),f'{kind} 합계 건수'),money(row.get('C'),f'{kind} 합계 금액'))
            continue
        em_name,em_id=parse_em(name,i)
        count=money(row.get('B'),f'{kind} {i}행 건수')
        amount=money(row.get('C'),f'{kind} {i}행 금액')
        if count<0 or amount<0: raise FormatError('음수 건수/금액은 허용하지 않습니다.')
        if em_id in employees: raise FormatError(f'{kind}: 직원번호 {em_id}가 중복되었습니다.')
        employees[em_id]={'name':em_name,'count':count,'amount':amount}
    sums=(sum(r['count'] for r in employees.values()),sum(r['amount'] for r in employees.values()))
    if reported is None:
        if employees: raise FormatError(f'{kind}: 합계 행이 없습니다.')
        reported = (0, 0)
    if sums!=reported: raise FormatError(f'{kind}: 직원별 합계 {sums}와 파일 합계 {reported}가 다릅니다.')
    return employees,sums


def parse_summary(blob):
    rows=read_xlsx(blob)
    if not rows or [rows[0].get(c,'').strip() for c in ('E','F','G')] != ['지불조건','총건수','총금액']:
        raise FormatError('수납현황 파일의 헤더를 찾을 수 없습니다.')
    totals=defaultdict(lambda:[0,0]); all_sum=None
    for i,row in enumerate(rows[1:],2):
        name=(row.get('E') or '').strip()
        if name and name not in ('선불','착불'):
            raise FormatError('수납현황에 알 수 없는 지불조건이 있습니다.')
        if name in ('선불','착불'):
            totals[name][0]+=money(row.get('F'),f'{i}행 총건수')
            totals[name][1]+=money(row.get('G'),f'{i}행 총금액')
        if (row.get('A') or '').strip()=='합계':
            if all_sum is not None: raise FormatError('수납현황 합계 행이 중복입니다.')
            all_sum=(money(row.get('F'),f'{i}행 건수'), money(row.get('G'),f'{i}행 금액'))
    # Exports may omit payment categories with no transactions.
    for kind in ('선불','착불'):
        totals.setdefault(kind, [0, 0])
    if any(v < 0 for pair in totals.values() for v in pair): raise FormatError('수납현황 음수는 허용하지 않습니다.')
    combined=(sum(v[0] for v in totals.values()),sum(v[1] for v in totals.values()))
    if all_sum is None or all_sum!=combined:
        raise FormatError(f'수납현황 소계 합산 {combined}와 전체 합계 {all_sum}가 다릅니다.')
    return dict(totals)


def reconcile(prepaid_blob, collect_blob, summary_blob, date):
    prepaid, ptotal=parse_detail(prepaid_blob,'선불')
    collect, ctotal=parse_detail(collect_blob,'착불')
    summary=parse_summary(summary_blob)
    checks=[]
    for label, actual in (('선불',ptotal),('착불',ctotal)):
        expected=summary[label]
        checks.append({'구분':label,'직원별 건수':actual[0],'수납현황 건수':expected[0],
                       '건수 차이':actual[0]-expected[0],'직원별 금액':actual[1],
                       '수납현황 금액':expected[1], '금액 차이':actual[1]-expected[1],
                       '검증': '일치' if list(actual)==expected else '불일치'})
    data=[]
    for key in sorted(set(prepaid)|set(collect)):
        p=prepaid.get(key,{}); c=collect.get(key,{})
        if p and c and p['name']!=c['name']:
            raise FormatError(f'직원번호 {key}: 선불({p["name"]})/착불({c["name"]}) 이름이 다릅니다.')
        data.append({'날짜':date,'EM번호':key,'EM':(p or c)['name'],
                    '선불건수':p.get('count',0),'선불':p.get('amount',0),
                    '착불건수':c.get('count',0),'착불':c.get('amount',0),
                    '정산키':f'{date}|{key}'})
    return data, checks, all(c['검증']=='일치' for c in checks)


def add_registered_zeros(rows, employees, date):
    current={x['EM번호']:x for x in rows}
    for em, name in employees.items():
        if em not in current:
            current[em]={'날짜':date,'EM번호':em,'EM':name,'선불건수':0,'선불':0,'착불건수':0,'착불':0,'정산키':f'{date}|{em}'}
    return sorted(current.values(),key=lambda r:(r['EM'],r['EM번호']))


def validate_filenames(names, day, *, branch=None):
    from datetime import date as Date
    try:
        if Date.fromisoformat(day).isoformat() != day: raise ValueError()
    except (ValueError, TypeError):
        raise FormatError('정산 날짜 형식을 확인하세요.')
    if len(names) != 3: raise FormatError('파일 3개가 필요합니다.')
    for filename, kind in zip(names, ('선불','착불','수납현황')):
        basename = str(filename).replace('\\','/').split('/')[-1]
        if branch is not None and {name for name in ('화순', '오치') if name in basename} != {branch}:
            raise FormatError(f'{kind}: 파일명에 선택한 집배점명({branch})만 넣어주세요.')
        if kind not in basename or not basename.lower().endswith('.xlsx'):
            raise FormatError(f'{kind} 칸에 올바른 xlsx 파일을 선택하세요.')
        # These exports have no report date in cells: require a dated filename.
        match = re.match(r'^(\d{4})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)', basename)
        if not match:
            raise FormatError(f'{kind}: 파일명 앞에 업무 날짜 YYYYMMDD가 필요합니다.')
        if '-'.join(match.groups()) != day:
            raise FormatError(f'{kind}: 파일명 날짜와 선택한 정산 날짜가 다릅니다.')


def prepare_settlement(blobs, names, day, employees):
    validate_filenames(names, day)
    if len(blobs) != 3: raise FormatError('파일 3개가 필요합니다.')
    rows, checks, valid = reconcile(*blobs, day)
    if not valid: raise FormatError('건수 또는 금액이 수납현황과 다릅니다. 저장할 수 없습니다.')
    if not employees: raise FormatError('사용 중인 직원이 없습니다.')
    unknown = [r for r in rows if r['EM번호'] not in employees]
    if unknown: raise FormatError('엑셀에 사용 중인 직원 DB에 없는 EM번호가 있습니다. 직원 관리를 확인하세요.')
    # Identity is EM number; Notion's name is authoritative.
    rows = [dict(r, EM=employees[r['EM번호']]) for r in rows]
    return add_registered_zeros(rows, employees, day), checks


def monthly_statistics(rows, year, month):
    """Daily sums across all staff; shortages and overpayments never cancel out."""
    grouped = {}
    for row in rows:
        day = row['날짜'][:10]
        if not day.startswith(f'{year:04d}-{month:02d}-'): continue
        item = grouped.setdefault(day, {'day':day})
        for field in ('선불','착불','공제건수','공제금액','합계','입금금액'):
            item[field] = item.get(field,0) + row.get(field,0)
        balance = row['합계'] - row.get('입금금액',0)
        item['미입금금액'] = item.get('미입금금액',0) + max(balance,0)
        item['초과입금금액'] = item.get('초과입금금액',0) + max(-balance,0)
        item['정산인원'] = item.get('정산인원',0) + 1
    result = []
    for day,item in sorted(grouped.items()):
        result.append({'날짜':item.pop('day'), **item})
    if result:
        result.append({'날짜':'월 합계', **{field:sum(item[field] for item in result) for field in result[0] if field != '날짜'}})
    return result


def employee_ledger(rows, year, month, openings=None, as_of=None):
    """Compute each employee's running balance through month end, without mutating history."""
    from datetime import date
    import calendar
    start = date(year,month,1).isoformat()
    end = date(year,month,calendar.monthrange(year,month)[1]).isoformat()
    if as_of is not None:
        if date.fromisoformat(as_of).isoformat() != as_of or not start <= as_of <= end:
            raise FormatError('미입금 기준일은 선택한 정산월 안의 날짜여야 합니다.')
        end = as_of
    openings = openings or {}
    accounts = {}; details = []
    fields = ('선불','착불','공제건수','공제금액','합계','입금금액')
    for em, opening in openings.items():
        if opening.get('날짜') and opening['날짜'] > end: continue
        balance = opening.get('잔액',0)
        accounts[em] = {'성명':opening['성명'],'EM번호':em,'전월 이월':balance if not opening.get('날짜') or opening['날짜'] < start else 0,
                        '시작 잔액':balance if opening.get('날짜') and opening['날짜'] >= start else 0,
                        **{f:0 for f in fields},'누적 잔액':balance}
    # Left join the roster onto existing settlement dates without writing fake transactions.
    rows = list(rows)
    days = sorted({r['날짜'][:10] for r in rows if start <= r['날짜'][:10] <= end})
    present = {(r['날짜'][:10], r['EM번호']) for r in rows}
    for day in days:
        candidates = set(openings) | {r['EM번호'] for r in rows if r['날짜'][:10] <= day}
        for em in candidates:
            if (day, em) in present:
                continue
            opening = openings.get(em, {})
            if opening.get('날짜') and day < opening['날짜']:
                continue
            prior = [r for r in rows if r['EM번호'] == em and r['날짜'][:10] < day
                     and (not opening.get('날짜') or r['날짜'][:10] >= opening['날짜'])]
            balance = opening.get('잔액', 0) + sum(r['합계'] - r.get('입금금액', 0) for r in prior)
            registered = opening.get('등록일', '')
            month_roster = opening.get('사용여부', True) and (not registered or registered <= start
                or bool(opening.get('날짜') and opening['날짜'] <= days[0])
                or any(r['EM번호'] == em and r['날짜'][:10] <= days[0] for r in rows))
            if not balance and not month_roster:
                continue
            name = opening.get('성명') or (prior[-1]['성명'] if prior else em)
            rows.append({'성명':name, 'EM번호':em, '날짜':day, **{f:0 for f in fields},
                         '완료여부':False, '특이사항':'', '_display_only':True})
    for raw in sorted(rows,key=lambda r:(r['날짜'][:10],r['EM번호'])):
        day = raw['날짜'][:10]; em = raw['EM번호']
        if day > end: continue
        opening = openings.get(em,{})
        if opening.get('날짜') and day < opening['날짜']: continue
        account = accounts.setdefault(em, {'성명':raw['성명'],'EM번호':em,'전월 이월':0,'시작 잔액':0, **{f:0 for f in fields}, '누적 잔액':0})
        before = account['누적 잔액']
        delta = raw['합계'] - raw.get('입금금액',0)
        account['누적 잔액'] += delta
        if day < start:
            account['전월 이월'] += delta
        else:
            for f in fields: account[f] += raw.get(f,0)
            balance = account['누적 잔액']
            details.append(dict(raw, **{'이전 잔액':before,'당일 차액':delta,'누적 잔액':balance,
                                      '정산 상태':'정산 일치' if balance == 0 else '미입금' if balance > 0 else '초과입금'}))
    summary = []
    for account in sorted(accounts.values(),key=lambda a:(a['성명'],a['EM번호'])):
        balance = account['누적 잔액']
        summary.append(dict(account, 미입금금액=max(balance,0), 초과입금금액=max(-balance,0),
                            **{'정산 상태':'정산 일치' if balance == 0 else '미입금' if balance > 0 else '초과입금'}))
    return {'rows':details, 'summary':summary}
