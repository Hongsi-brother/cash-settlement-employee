"""Monthly workflow. Daily records are read-only; inputs remain distinct from zero."""
import copy
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import re
from zoneinfo import ZoneInfo
from monthly_settlement import COLUMNS, evaluate, month_end, signature, validate_number
from monthly_grid import original_formulas

LABELS = dict(COLUMNS, F='추가집하수수료', G='재정산차감', H='집하총수수료',
              O='거래처수량', P='거래처(천년)수수료', W='기타공제', AA='총수령액',
              AB='원본AB입력값', AC='원본AC차액')
GROUPS = {'집하':list('BCDEFGH'), '반품·배송':list('IJKLMN'),
          '기타수수료':list('OP'), '공제':list('RSTUVWXYZ')}
RATES = {'B3':('저단가 수수료율',.16),'C3':('고단가 수수료율',.24),
         'I3':('반품집하 단가',750),'L3':('배송 단가',750),
         'M3':('반품배송 단가',200),'AE3':('송장 단가',70)}

def now():return datetime.now(ZoneInfo('Asia/Seoul')).isoformat(timespec='seconds')
def is_formula(v):return isinstance(v,str) and v.startswith('=')
def ordered(doc):return sorted(doc['people'],key=lambda p:(p['name'],p['em']))
def input_columns(doc,person):
    return [c for c in COLUMNS if not is_formula(doc['cells'].get(f'{c}{person["row"]}'))]
def person_state(doc,p):
    if doc.get('status')=='확정':return '완료'
    values=[doc['cells'].get(f'{c}{p["row"]}') for c in input_columns(doc,p)]
    if all(v is None for v in values):return '미입력'
    if all(v is not None for v in values) and p.get('complete'):return '완료'
    return '작성중'
def fingerprint(doc):
    return signature({k:v for k,v in doc.items() if not k.startswith('_') and k not in ('updated_at',)})

def upgrade(doc):
    """Preserve all old amounts and frozen snapshots. Only new v2 drafts get new defaults."""
    result=copy.deepcopy(doc)
    if result.get('status')=='확정' or result.get('version',1)>=2:return result
    result['version']=2
    result.setdefault('extra',{})
    result.setdefault('cash_basis','source_21_20' if result.get('source_filename') else 'month_end')
    result.setdefault('audit',[]).append({'at':now(),'action':'월별정산 입력화면 전환','preserved':True})
    for p in result['people']:
        p.setdefault('complete',False)
        p.setdefault('origin','기존 월별정산')
    for addr,(_,default) in RATES.items():result['cells'].setdefault(addr,default)
    result['cells'].pop('K3',None)
    result['cells']['L3']=750
    for p in result['people']:
        a=f'S{p["row"]}'
        if is_formula(result['cells'].get(a)):
            result['cells'][a]=result['cells'][a].replace('*70','*$AE$3')
            result['formulas'][a]=result['cells'][a]
    return result

def create_document(branch,period):
    return {'version':2,'branch':branch,'period':period,'cells':{a:v for a,(_,v) in RATES.items()},
            'people':[],'formulas':{},'extra':{},'revision':0,'audit':[],
            'cash_basis':'month_end','cash_period_note':'당월 말일까지의 일일정산 누적잔액',
            'sheet_template':'monthly-workflow-v2'}

def add_person(doc,name,em,origin='직접추가'):
    name=name.strip();em=em.strip()
    if not name or len(name)>80 or not re.fullmatch(r'[0-9]{5,12}',em):
        raise ValueError('성명과 5~12자리 숫자 EM번호를 입력하세요.')
    if any(p.get('em')==em for p in doc['people']):raise ValueError('이미 포함된 EM번호입니다.')
    if doc.get('status')=='확정':raise ValueError('확정된 정산은 수정할 수 없습니다.')
    result=copy.deepcopy(doc);r=max((p['row'] for p in result['people']),default=3)+1
    if r>250:raise ValueError('정산 인원은 247명 이하로 입력하세요.')
    person={'row':r,'name':name,'em':em,'origin':origin,'complete':False}
    result['people'].append(person)
    for c in COLUMNS:result['cells'][f'{c}{r}']=None
    formulas=original_formulas(name,r,doc['branch'])
    for a,f in formulas.items():
        # Same formula, but the 70 won invoice rate is a month-specific setting.
        if a.startswith('S'):f=f.replace('*70','*$AE$3')
        result['cells'][a]=f;result['formulas'][a]=f
    result.setdefault('extra',{})[em]={'AB':None}
    result['audit'].append({'at':now(),'action':'인원추가','em':em,'origin':origin})
    return result

def required_staff(report):
    people={r['EM번호']:r.get('성명',r.get('EM','')) for r in report['rows']}
    for r in report['summary']:
        if r.get('누적 잔액') or r.get('전월 이월') or r.get('시작 잔액'):
            people[r['EM번호']]=r['성명']
    return people

def sync_people(doc,report):
    result=copy.deepcopy(doc)
    if result.get('status')=='확정':return result
    existing={p['em'] for p in result['people']}
    for em,name in sorted(required_staff(report).items(),key=lambda t:(t[1],t[0])):
        if em not in existing:
            result=add_person(result,name,em,'일일정산');existing.add(em)
    return result

def rows(doc):
    records={r['EM번호']:r for r in evaluate(doc)};out=[]
    for p in ordered(doc):
        record=records[p['em']];r=p['row']
        record.update({'입력상태':person_state(doc,p),'_row':r})
        ab=doc.get('extra',{}).get(p['em'],{}).get('AB')
        record['원본AB입력값']=ab
        record['원본AC차액']=record['실수령액']-(ab or 0)
        out.append(record)
    return out

def apply_changes(doc,changes):
    if doc.get('status')=='확정':raise ValueError('확정된 정산은 수정할 수 없습니다.')
    if not isinstance(changes,dict) or not changes or len(changes)>3000:raise ValueError('입력 범위를 확인하세요.')
    result=copy.deepcopy(doc);people={p['row']:p for p in result['people']}
    for address,raw in changes.items():
        m=re.fullmatch(r'([A-Z]{1,2})([1-9][0-9]{0,2})',address)
        if not m:raise ValueError('잘못된 입력 주소입니다.')
        col,r=m.group(1),int(m.group(2));p=people.get(r)
        if address in RATES:
            text=str(raw).replace(',','').strip();v=validate_number(text)
            if v<0 or (address in ('B3','C3') and v>1):raise ValueError('수수료율은 0~1, 단가는 0 이상으로 입력하세요.')
            if address=='L3' and v!=750:raise ValueError('배송 단가는 750원만 사용할 수 있습니다.')
            if address not in ('B3','C3') and int(v)!=v:raise ValueError('단가는 정수로 입력하세요.')
            result['cells'][address]=v
            for person in result['people']:person['complete']=False
            continue
        if not p or col not in [*COLUMNS,'AB']:raise ValueError('입력할 수 없는 셀입니다.')
        if col!='AB' and is_formula(doc['cells'].get(address)):raise ValueError('자동 계산 항목은 수정할 수 없습니다.')
        text='' if raw is None else str(raw).replace(',','').strip()
        v=None if text=='' else validate_number(text)
        if v is not None and int(v)!=v:raise ValueError('수량과 금액은 정수로 입력하세요.')
        if v is not None and col in ('D','I','K','M','O') and v<0:raise ValueError('수량은 0 이상으로 입력하세요.')
        if col=='AB':result.setdefault('extra',{}).setdefault(p['em'],{})['AB']=v
        else:result['cells'][address]=v
        p['complete']=False
    evaluate(result)
    # Any edit invalidates the previous month-end reconciliation.
    result.pop('cash_signature',None)
    result['updated_at']=now()
    return result

def mark_complete(doc,em,fill_blanks=False):
    result=copy.deepcopy(doc);p=next(p for p in result['people'] if p['em']==em)
    if result.get('status')=='확정':raise ValueError('확정된 정산은 수정할 수 없습니다.')
    for c in input_columns(result,p):
        addr=f'{c}{p["row"]}'
        if result['cells'].get(addr) is None:
            if not fill_blanks:raise ValueError('미입력 항목이 있습니다. 0원인 항목도 확인하여 입력하세요.')
            result['cells'][addr]=0
    p['complete']=True
    return result

def reconcile_cash(doc,report):
    """Manual R remains untouched. Closing uses a full month-end signed balance only."""
    from monthly_settlement import link_balances
    missing=set(required_staff(report))-{p['em'] for p in doc['people']}
    if missing:raise ValueError('해당 월 일일정산 직원이 누락되었습니다. 정산 대상을 갱신하세요.')
    result=copy.deepcopy(doc)
    if result.get('cash_basis')!='month_end':
        raise ValueError('전월21일~당월20일 자료는 월말 이월금과 직접 상계할 수 없습니다. 월말 기준으로 금액을 정리한 후 대조하세요.')
    linked=link_balances(doc,report['summary'])
    for p,record in zip(doc['people'],evaluate(doc)):
        value=doc['cells'].get(f'R{p["row"]}')
        if value is None or record['미입금액']!=linked['cash_balances'][p['em']]:
            raise ValueError(p['name']+' 미입금액을 월말 일일정산 잔액과 확인하세요. 자동 덮어쓰지 않습니다.')
    result['cash_signature']=linked['cash_signature'];result['cash_balances']=linked['cash_balances']
    result['cash_checked_at']=now()
    return result

def completion_errors(doc):
    errors=[p['name']+' 입력을 완료하세요.' for p in doc['people'] if person_state(doc,p)!='완료']
    if doc['cells'].get('L3')!=750:errors.append('배송 단가는 750원이어야 합니다.')
    return errors

def correction(doc,reason):
    if doc.get('status')!='확정' or len(reason.strip())<5:raise ValueError('확정 정산과 5자 이상의 수정 사유가 필요합니다.')
    result=copy.deepcopy(doc);result['status']='수정작성중';result['correction_reason']=reason.strip()
    result['_correcting_revision']=doc['revision']
    return result
