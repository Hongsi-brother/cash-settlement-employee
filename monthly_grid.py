"""Spreadsheet layout and edits for monthly commission statements."""
import copy
import hashlib
import json
from pathlib import Path
import re
import unicodedata
from html import escape
from monthly_settlement import COLUMNS,evaluate,validate_number


def template():
    return json.loads(Path(__file__).with_name('monthly_template.json').read_text())


def original_formulas(name,row,branch):
    from openpyxl.formula.translate import Translator
    layout=template()
    digest=hashlib.sha256(unicodedata.normalize('NFC',name).encode()).hexdigest()
    profile=next((p for p in layout['profiles'] if branch=='오치' and p['name_hash']==digest),layout['profiles'][1])
    return {f'{col}{row}':Translator(formula,origin=f'{col}{profile["row"]}').translate_formula(f'{col}{row}') for col,formula in profile['formulas'].items()}


def apply_original_template(doc,new=False):
    """Keep inputs, explicit overrides and confirmed snapshots; seed new sheets from source formulas."""
    if doc.get('status')=='확정' or doc.get('sheet_template') or doc.get('source_filename'):return doc
    result=copy.deepcopy(doc); output=evaluate(doc)
    for addr,value in template()['rates'].items():result['cells'].setdefault(addr,value)
    for person,values in zip(result['people'],output):
        r=person['row'];formulas=original_formulas(person['name'],r,doc['branch'])
        for col in COLUMNS:
            addr=f'{col}{r}';old=doc['cells'].get(addr,0)
            if addr in formulas:
                # A numeric cell with a recorded original formula is an explicit user override.
                overridden=not isinstance(old,str) and addr in doc.get('formulas',{}) and not new
                if not overridden:result['cells'][addr]=formulas[addr]
                result['formulas'][addr]=formulas[addr]
            elif isinstance(old,str) and old.startswith('='):
                result['cells'][addr]=0 if new else values[COLUMNS[col]]
                result['formulas'].pop(addr,None)
    result['sheet_template']='original-summary-v1'
    return result


def apply_grid_edit(doc,event,frozen=False):
    if frozen:raise ValueError('확정된 정산은 수정할 수 없습니다.')
    edits=event.get('changes',{})
    if not isinstance(edits,dict) or not edits or len(edits)>3000:raise ValueError('입력 범위를 확인하세요.')
    rows={p['row'] for p in doc['people']};rates=set(template()['rates']);updated=copy.deepcopy(doc)
    for address,value in edits.items():
        match=re.fullmatch(r'([A-Z]{1,2})([1-9][0-9]{0,2})',str(address))
        if not match:raise ValueError('입력 셀 주소를 확인하세요.')
        col,r=match.group(1),int(match.group(2))
        if address not in rates and (r not in rows or col not in COLUMNS):raise ValueError('입력할 수 없는 셀입니다.')
        old=doc['cells'].get(address,0)
        if isinstance(old,str) and old.startswith('='):raise ValueError('수식 셀은 직접 입력할 수 없습니다. 자동 계산 금액 조정을 이용하세요.')
        raw=str(value).replace(',','').strip()
        val=validate_number(raw if raw else 0)
        if address in rates and val<0:raise ValueError('단가·수수료율은 0 이상이어야 합니다.')
        if address not in rates and (int(val)!=val):raise ValueError('수량과 금액은 정수로 입력하세요.')
        if col in ('D','I','K','M','O') and r in rows and val<0:raise ValueError('수량은 0 이상이어야 합니다.')
        updated['cells'][address]=val
    evaluate(updated)
    return updated


def grid_payload(doc,frozen=False):
    from openpyxl.utils.cell import range_boundaries,get_column_letter
    layout=template();cols=['A',*COLUMNS];widths=layout['widths'];values=evaluate(doc)
    starts={};covered=set()
    for merged in layout['merges']:
        c1,r1,c2,r2=range_boundaries(merged);starts[(r1,c1)]=(r2-r1+1,c2-c1+1)
        covered.update((r,c) for r in range(r1,r2+1) for c in range(c1,c2+1) if (r,c)!=(r1,c1))
    entries={};formulas={};cells_html=[]
    def input_cell(address,value,header=False):
        entries[address]=value
        text=f'{value:,}'
        disabled=' readonly' if frozen else ''
        return f'<input data-cell="{address}" aria-label="{address}" inputmode="decimal" value="{text}"{disabled}>'
    cells_html.append('<div class="sheet-toolbar"><strong data-address>셀 선택</strong><span data-formula>직접 입력할 셀을 선택하세요. 계산식은 수식 셀을 클릭하면 표시됩니다.</span><span class="sheet-pending" role="status"></span></div>')
    cells_html.append('<div class="sheet-scroll"><table aria-label="정산총괄 입력표"><colgroup><col style="width:40px">'+''.join(f'<col style="width:{widths[col]}px">' for col in cols)+'</colgroup><thead><tr class="letters"><th></th>'+''.join(f'<th>{c}</th>' for c in cols)+'</tr>')
    for r in range(1,4):
        cells_html.append(f'<tr class="header h{r}"><th class="row-number">{r}</th>')
        for c,col in enumerate(cols,1):
            if (r,c) in covered:continue
            address=f'{col}{r}';rs,cs=starts.get((r,c),(1,1));label=layout['headers'].get(address,'')
            if address=='A1':label=f'{int(doc["period"][5:])}월'
            content=input_cell(address,doc['cells'].get(address,layout['rates'][address]),True) if address in layout['rates'] else escape(label).replace('\n','<br>')
            cells_html.append(f'<th rowspan="{rs}" colspan="{cs}" class="{ "frozen-name" if col=="A" else ""}">{content}</th>')
        cells_html.append('</tr>')
    cells_html.append('</thead><tbody>')
    for person,record in zip(doc['people'],values):
        r=person['row'];cells_html.append(f'<tr><th class="row-number">{r}</th><th class="frozen-name">{escape(person["name"])}</th>')
        for col,label in COLUMNS.items():
            address=f'{col}{r}';raw=doc['cells'].get(address,0)
            if isinstance(raw,str) and raw.startswith('='):
                formulas[address]=raw;entries[address]=record[label]
                content=f'<span>{record[label]:,}</span>';attrs=f'class="formula" tabindex="0" data-formula-cell="{address}" title="{escape(raw,quote=True)}"'
            else:content=input_cell(address,raw);attrs='class="entry"'
            cells_html.append(f'<td {attrs}>{content}</td>')
        cells_html.append('</tr>')
    last=max((p['row'] for p in doc['people']),default=3);cells_html.append(f'<tr class="totals"><th class="row-number">{last+1}</th><th class="frozen-name">합계</th>')
    for col,label in COLUMNS.items():
        amount=sum(r[label] for r in values)
        cells_html.append(f'<td data-total="{col}" title="=SUM({col}4:{col}{last})">{amount:,}</td>')
    cells_html.append('</tr></tbody></table></div>')
    return {'html':''.join(cells_html),'values':entries,'formulas':formulas,
            'structure':str([(p['row'],p['name']) for p in doc['people']])+str(frozen)+str(sorted(formulas)),
            'frozen':frozen}

GRID_CSS='''
:host {font-family:"Malgun Gothic",system-ui,sans-serif;color:#243e35;font-size:14px}
.sheet-toolbar{display:flex;align-items:center;gap:14px;min-height:38px;padding:6px 12px;background:#f6f8f6;border:1px solid #d6dfd9;border-bottom:0;font-size:13px}
.sheet-toolbar strong{min-width:60px}.sheet-toolbar [data-formula]{white-space:pre-wrap;flex:1}.sheet-pending{color:#986500;font-size:12px}
.sheet-scroll{max-height:660px;overflow:auto;border:1px solid #cdd8d1;background:#fff}
table{border-collapse:separate;border-spacing:0;table-layout:fixed;width:max-content;min-width:100%;font-size:14px}
th,td{box-sizing:border-box;border-right:1px solid #dce3de;border-bottom:1px solid #dce3de;padding:0;height:36px;text-align:right;vertical-align:middle;font-variant-numeric:tabular-nums}
thead th{text-align:center;background:#edf3ef;font-weight:600;font-size:12px;line-height:1.4;padding:4px;white-space:normal}
.letters th{height:24px;background:#e9eeeb;font-weight:500;color:#6c7b71;position:sticky;top:0;z-index:5}
.header th{position:sticky;z-index:4}.h1 th{top:24px;height:30px}.h2 th{top:54px;height:34px}.h3 th{top:88px;height:34px}
.row-number{position:sticky;left:0;z-index:2;background:#f0f3f1!important;width:40px;color:#7d8a81;text-align:center;font-size:12px;font-weight:400}
.frozen-name{position:sticky;left:40px;z-index:2;text-align:center;background:#fff;font-size:14px;font-weight:600;box-shadow:1px 0 #cdd8d1}
thead .frozen-name,thead .row-number{z-index:7;background:#edf3ef}
input{box-sizing:border-box;border:0;border-radius:0;background:transparent;width:100%;height:35px;padding:6px 8px;text-align:right;font:inherit;color:#243e35;outline:none}
input:focus{box-shadow:inset 0 0 0 2px #12745a;background:#f5fbf7}input[readonly]{color:#56665b}
.formula{background:#f6f8f6;padding:6px 8px;cursor:default;color:#294b3b}.formula:focus{outline:2px solid #12745a;outline-offset:-2px}
.header input{height:28px;color:#176b51;font-weight:600;font-size:13px}
.totals th,.totals td{position:sticky;bottom:0;background:#e7f0e9;font-weight:700;border-top:2px solid #9eb6a5;padding:6px 8px;height:38px;z-index:3}
.totals .row-number,.totals .frozen-name{z-index:4}tbody tr:hover .entry{background:#fcfdfb}
'''

GRID_JS='''
export default function({data,parentElement,setTriggerValue}) {
    const state=parentElement.__sheet || (parentElement.__sheet={pending:{},counter:0});
    const rebuild=state.structure!==data.structure;
    if(rebuild){parentElement.innerHTML=data.html;state.structure=data.structure;state.pending={};}
    state.data=data;
    const inputs=()=>Array.from(parentElement.querySelectorAll('input[data-cell]'));
    const status=()=>parentElement.querySelector('.sheet-pending');
    const show=(address)=>{parentElement.querySelector('[data-address]').textContent=address;parentElement.querySelector('[data-formula]').textContent=state.data.formulas[address] || '직접 입력';};
    const format=n=>Number(n).toLocaleString('ko-KR',{maximumFractionDigits:10});
    const flush=()=>{
        if(Object.keys(state.pending).length){
            const changes=state.pending;state.pending={};status().textContent='계산 중…';
            setTriggerValue('edit',{id:String(Date.now())+'-'+(++state.counter),changes});
        }
    };
    if(!rebuild){
        inputs().forEach(el=>{if(!el.matches(':focus'))el.value=format(data.values[el.dataset.cell]??0);});
        parentElement.querySelectorAll('[data-formula-cell]').forEach(el=>{el.querySelector('span').textContent=format(data.values[el.dataset.formulaCell]??0);el.title=data.formulas[el.dataset.formulaCell]||'';});
        const fresh=document.createElement('div');fresh.innerHTML=data.html;
        parentElement.querySelectorAll('[data-total]').forEach(el=>{el.textContent=fresh.querySelector('[data-total="'+el.dataset.total+'"]').textContent;});
        status().textContent='';
    }
    inputs().forEach((el,index)=>{
        el.onfocus=()=>show(el.dataset.cell);
        el.oninput=()=>{state.pending[el.dataset.cell]=el.value;status().textContent='입력 중';};
        el.onblur=flush;
        el.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();el.blur();const next=inputs()[index+1];if(next)next.focus();}};
        el.onpaste=e=>{
            const text=e.clipboardData.getData('text');if(!text.includes('\\t')&&!text.includes('\\n'))return;
            e.preventDefault();const match=el.dataset.cell.match(/^([A-Z]+)([0-9]+)$/);
            const colNumber=s=>Array.from(s).reduce((n,c)=>n*26+c.charCodeAt(0)-64,0);
            const colName=n=>{let s='';while(n){n--;s=String.fromCharCode(65+n%26)+s;n=Math.floor(n/26);}return s;};
            const first=colNumber(match[1]),row=Number(match[2]);
            text.replace(/\\r/g,'').replace(/\\n$/,'').split('\\n').forEach((line,dr)=>line.split('\\t').forEach((value,dc)=>{
                const address=colName(first+dc)+(row+dr);const target=parentElement.querySelector('input[data-cell="'+address+'"]');
                if(target&&!target.readOnly){target.value=value;state.pending[address]=value;}
            }));flush();
        };
    });
    parentElement.querySelectorAll('[data-formula-cell]').forEach(el=>{el.onclick=()=>show(el.dataset.formulaCell);el.onfocus=el.onclick;});
}
'''
