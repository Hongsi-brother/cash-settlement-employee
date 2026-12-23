"""Branch/month-specific settlement rules. No daily writes."""
import copy
import re
from decimal import Decimal,ROUND_HALF_UP
from monthly_settlement import COLUMNS,evaluate,signature
from monthly_model import required_staff,now

ITEMS={'pickup':'집하','return_pickup':'반품집하수수료','delivery':'배송수수료','return_delivery':'반품배송',
       'invoice':'송장비','claim':'클레임','plate':'배번호관리비','registration':'등록비',
       'unpaid':'미입금액','other':'기타','penalty':'미출발패널티','shared_claim':'공동클레임',
       'helper':'분류도우미','advertising':'광고비','additional_fee':'추가수수료'}
COUNT_ITEMS=('return_pickup','delivery','return_delivery')
DELIVERY_ZONES={'town_delivery':'읍배송','rural_delivery':'면배송'}
DEDUCTIONS=('invoice','claim','plate','registration','unpaid','other','penalty','shared_claim')
FIELDS={'pickup_amount':'집하금액','pickup_low':'저단가집하금액','pickup_high':'고단가집하금액',
        'pickup_count':'집하수량','rice':'쌀','cabbage':'배추','holiday':'휴일배송','resettlement':'재정산공제',
        'return_pickup_count':'반품집하수량','return_pickup_amount':'반품집하금액','delivery_count':'배송수량',**{k+'_count':v+'수량' for k,v in DELIVERY_ZONES.items()},'return_delivery_count':'반품배송수량',
        'additional_fee':'추가수수료',
        'claim':'클레임','plate':'배번호관리비','registration':'등록비','other':'기타','penalty':'미출발패널티',
        'shared_claim':'공동클레임','helper':'분류도우미','advertising':'광고비'}
GROUPS={'집하':['pickup_amount','pickup_low','pickup_high','pickup_count','rice','cabbage','holiday','resettlement'],
        '수량입력':[k+'_count' for k in COUNT_ITEMS],
        '지급·공제':['helper','advertising','claim','plate','registration','other','penalty','shared_claim']}

POST_DEDUCTION_ITEMS=('helper','advertising')

EXTRA_FIELDS=('rice','cabbage','holiday')
OCHI_PICKUP_RATES={'pickup_low_rate':0.16,'pickup_high_rate':0.24}


def with_ochi_pickup_rates(branch, config):
    if branch != '오치' or config['pickup_mode'] != 'split':
        return config
    missing = {key: rate for key, rate in OCHI_PICKUP_RATES.items()
               if config[key] is None}
    return {**config, **missing} if missing else config

def extra_input(entry):
    values=[entry.get(k) for k in EXTRA_FIELDS]
    return None if all(v is None for v in values) else sum(v or 0 for v in values)


RETURN_PICKUP_DEFAULT_PERCENT = 80


RETURN_PICKUP_MODES = {'unit': '수량 × 단가', 'percent': '금액 × 수수료율'}


def return_pickup_mode(config):
    default = 'percent' if config['pickup_mode']=='single' else 'unit'
    return config.get('return_pickup_mode', default)


def default_config(branch):
    return with_ochi_pickup_rates(branch, {'pickup_mode':'split' if branch=='오치' else 'single',
        'pickup_rate':None,'pickup_low_rate':None,'pickup_high_rate':None,
        'rates':{'return_pickup':750,'delivery':750,**({k:750 for k in DELIVERY_ZONES} if branch=='화순' else {}),'return_delivery':200,'invoice':70},
        'invoice_return_only':['2766584'] if branch=='오치' else [],
        'rounding':10,'items':{k:{'enabled':True,'show':True,'input':True} for k in ITEMS if k!='additional_fee' or branch=='화순'}})

def fresh(branch,period,previous=None):
    if previous and previous.get('branch')!=branch:raise ValueError('다른 지점의 설정을 이어받을 수 없습니다.')
    config=copy.deepcopy(previous['config']) if previous and previous.get('version')==3 else default_config(branch)
    config['pickup_mode']=default_config(branch)['pickup_mode']
    config=with_ochi_pickup_rates(branch,config)
    if branch=='화순':
        for zone in DELIVERY_ZONES:config['rates'].setdefault(zone,config['rates']['delivery'])
        config.pop('legacy_delivery',None)
    config.setdefault('invoice_return_only',default_config(branch)['invoice_return_only'])
    return rebuild({'version':3,'branch':branch,'period':period,'config':config,'entries':{},'people':[],
                    'cash_loaded':{},'revision':0,'audit':[],'cash_basis':'month_end'})

def fields(config,visible=False):
    out=[]
    for key in FIELDS:
        item='pickup' if key.startswith('pickup_') or key in ('rice','cabbage','holiday','resettlement') else key[:-6] if key.endswith('_count') else key
        if key=='return_pickup_amount':
            if return_pickup_mode(config)!='percent':continue
            item='return_pickup'
        if item in DELIVERY_ZONES:
            if item not in config['rates']:continue
            item='delivery'
        if key=='delivery_count' and 'town_delivery' in config['rates'] and not config.get('legacy_delivery'):continue
        count_for_invoice=key in ('pickup_count','return_pickup_count') and config['items']['invoice']['enabled']
        if item not in config['items']:continue
        if not config['items'][item]['enabled'] and not count_for_invoice:continue
        if visible and not config['items'][item]['input'] and not count_for_invoice:continue
        if key=='pickup_amount' and config['pickup_mode']!='single':continue
        if key in ('pickup_low','pickup_high') and config['pickup_mode']!='split':continue
        out.append(key)
    return out

def validate_config(config,complete=False):
    if config['pickup_mode'] not in ('single','split'):raise ValueError('집하 체계를 확인하세요.')
    if type(config.get('deduct_one_won', False)) is not bool:raise ValueError('총수령액 1원 차감 설정을 확인하세요.')
    if config['rounding'] not in (1,10):raise ValueError('반올림 단위는 1원 또는 10원입니다.')
    if set(config['items']) | {'additional_fee'} != set(ITEMS):raise ValueError('정산 항목 설정을 확인하세요.')
    for item in config['items'].values():
        if set(item)!= {'enabled','show','input'} or any(type(v) is not bool for v in item.values()):raise ValueError('항목 표시 설정을 확인하세요.')
    for key in ('pickup_rate','pickup_low_rate','pickup_high_rate'):
        v=config[key]
        if v is not None and (isinstance(v,bool) or not isinstance(v,(int,float)) or not 0<=v<=1):raise ValueError('수수료율은 0~100%로 설정하세요.')
    if return_pickup_mode(config) not in RETURN_PICKUP_MODES:raise ValueError('반품집하 계산 방식을 확인하세요.')
    rate=config.get('return_pickup_amount_percent', RETURN_PICKUP_DEFAULT_PERCENT)
    if type(rate) not in (int,float) or not 0<=rate<=100:raise ValueError('반품집하 수수료율은 0~100%로 설정하세요.')
    for key in (*COUNT_ITEMS,'invoice',*(k for k in DELIVERY_ZONES if k in config['rates'])):
        v=config['rates'][key]
        if isinstance(v,bool) or not isinstance(v,int) or not 0<=v<=10000000:raise ValueError('단가는 0 이상의 정수로 설정하세요.')
    overrides=config.get('invoice_return_only',[])
    if not isinstance(overrides,list) or any(not isinstance(em,str) or not em.isdigit() for em in overrides) or len(overrides)!=len(set(overrides)):raise ValueError('직원별 송장비 기준을 확인하세요.')
    if complete and config['items']['pickup']['enabled']:
        keys=['pickup_rate'] if config['pickup_mode']=='single' else ['pickup_low_rate','pickup_high_rate']
        if any(config[k] is None for k in keys):raise ValueError('설정에서 집하 수수료율을 입력하세요.')

def unpaid_input(doc,em):
    manual=doc.get('manual_unpaid',{})
    return manual[em] if em in manual else doc.get('cash_loaded',{}).get(em)


def truncate_tens(value):
    return int(Decimal(value) / 10) * 10


def amount(doc,em):
    c=doc['config'];e=doc['entries'][em]
    def n(k):return Decimal(str(e.get(k) or 0))
    truncate = doc.get('truncate_items_to_tens', False)
    def rounded(v):return int(Decimal(str(v)).quantize(Decimal(1 if c['rounding']==1 else '1E1'),rounding=ROUND_HALF_UP))
    values={key:0 for key in ITEMS};base=Decimal(0);extra=0;resettle=0
    if c['items']['pickup']['enabled']:
        if c['pickup_mode']=='single':base=n('pickup_amount')*Decimal(str(c['pickup_rate'] or 0))
        else:base=n('pickup_low')*Decimal(str(c['pickup_low_rate'] or 0))+n('pickup_high')*Decimal(str(c['pickup_high_rate'] or 0))
        extra=int(n('rice')+n('cabbage')+n('holiday'));resettle=int(n('resettlement'))
    pickup_base = truncate_tens(base) if truncate else rounded(base)
    if truncate:
        extra = truncate_tens(extra)
        resettle = truncate_tens(resettle)
    values['pickup'] = pickup_base + extra
    for key in COUNT_ITEMS:
        if c['items'][key]['enabled']:values[key]=int(n(key+'_count'))*c['rates'][key]
    if return_pickup_mode(c)=='percent' and c['items']['return_pickup']['enabled'] and 'return_pickup_amount' in e:
        rate = Decimal(str(c.get('return_pickup_amount_percent', RETURN_PICKUP_DEFAULT_PERCENT)))
        fee = n('return_pickup_amount') * rate / 100
        values['return_pickup'] = truncate_tens(fee) if truncate else int(fee.quantize(Decimal(1), rounding=ROUND_HALF_UP))
    if truncate:
        values['delivery'] = truncate_tens(values['delivery'])
    if c['items']['delivery']['enabled']:
        for zone in DELIVERY_ZONES:
            if zone in c['rates']:
                fee = int(n(zone+'_count')) * c['rates'][zone]
                values['delivery'] += truncate_tens(fee) if truncate else fee
    # Missing override on legacy monthly documents preserves their calculation.
    if c['items']['invoice']['enabled']:
        count=n('return_pickup_count')
        if em not in c.get('invoice_return_only',[]):count+=n('pickup_count')
        values['invoice']=int(count)*c['rates']['invoice']
    for key in ('claim','plate','registration','other','penalty','shared_claim','helper','advertising'):
        if c['items'][key]['enabled']:values[key]=int(n(key))
    if c['items']['unpaid']['enabled']:values['unpaid']=unpaid_input(doc,em) or 0
    if doc['branch']=='화순' and c['items'].get('additional_fee',{}).get('enabled'):
        values['additional_fee']=int(n('additional_fee'))
    if truncate:
        values = {key: truncate_tens(value) for key, value in values.items()}
    additions = sum(values[key] for key in POST_DEDUCTION_ITEMS)
    after_deductions = doc.get('post_deduction_payments', False)
    paid = values['pickup'] + values['additional_fee'] + sum(values[k] for k in COUNT_ITEMS) + (0 if after_deductions else additions)
    if not truncate:
        paid = rounded(paid)
    deducted=sum(values[k] for k in DEDUCTIONS)+resettle
    net = paid-deducted+(additions if after_deductions else 0)
    if not truncate:
        net = rounded(net)
    if c.get('deduct_one_won'):
        net -= 1
    return dict(values,pickup_base=pickup_base,pickup_extra=extra,resettlement=resettle,
                gross=paid,deductions=deducted,net=net)


def add(doc,name,em,origin='직접추가'):
    name=name.strip();em=em.strip()
    if doc.get('status')=='확정':raise ValueError('확정된 정산은 수정할 수 없습니다.')
    if not name or len(name)>80 or not re.fullmatch(r'\d{5,12}',em):raise ValueError('성명과 5~12자리 숫자 EM번호를 입력하세요.')
    if any(p['em']==em for p in doc['people']):raise ValueError('이미 등록된 EM번호입니다.')
    result=copy.deepcopy(doc);r=max((p['row'] for p in result['people']),default=3)+1
    if r>250:raise ValueError('정산 인원이 너무 많습니다.')
    result['people'].append({'name':name,'em':em,'row':r,'origin':origin,'complete':False})
    result['entries'][em]={k:None for k in FIELDS
                           if (k!='return_pickup_amount' or return_pickup_mode(result['config'])=='percent')
                           and (k!='additional_fee' or doc['branch']=='화순')};result.pop('cash_signature',None)
    return rebuild(result)

def sync(doc,report):
    if doc.get('status')=='확정':return doc
    result=copy.deepcopy(doc);existing={p['em'] for p in result['people']}
    config=with_ochi_pickup_rates(result['branch'],result['config'])
    if config is not result['config'] or not result.get('truncate_items_to_tens') or (result['branch']=='화순' and
            (not result.get('post_deduction_payments') or 'additional_fee' not in config['items'])):
        result['config']=config
        result=rebuild(result)
    for em,name in sorted(required_staff(report).items(),key=lambda t:(t[1],t[0])):
        if em not in existing:result=add(result,name,em,'일일정산');existing.add(em)
    return result

def state(doc,p):
    if doc.get('status')=='확정':return '완료'
    values=[doc['entries'][p['em']].get(k) for k in fields(doc['config'])]
    if doc['config']['items']['unpaid']['enabled']:values.append(unpaid_input(doc,p['em']))
    if all(v is None for v in values):return '미입력'
    return '완료' if p.get('complete') and all(v is not None for v in values) else '작성중'

def edit(doc,changes):
    if doc.get('status')=='확정':raise ValueError('확정된 정산은 수정할 수 없습니다.')
    result=copy.deepcopy(doc)
    for em,record in changes.items():
        record=dict(record)
        if 'pickup_extra' in record:
            if any(k in record for k in EXTRA_FIELDS):raise ValueError('추가지급 합계와 개별 항목은 동시에 수정할 수 없습니다.')
            raw=record.pop('pickup_extra')
            record.update(rice=raw,cabbage=None,holiday=None)
        if em not in result['entries']:raise ValueError('직원번호를 확인하세요.')
        for key,raw in record.items():
            manual_cash=key=='unpaid_manual' and result['config']['items']['unpaid']['enabled']
            if not manual_cash and key not in fields(result['config']):raise ValueError('자동 계산 항목은 수정할 수 없습니다.')
            text='' if raw is None else str(raw).replace(',','').strip()
            try:v=None if text=='' else Decimal(text)
            except Exception:raise ValueError('수량과 금액은 숫자로 입력하세요.') from None
            if v is not None and (not v.is_finite() or v!=v.to_integral_value() or (v<0 and not manual_cash) or abs(v)>9_000_000_000_000_000):raise ValueError('수량과 금액은 0 이상의 정수로 입력하세요. 재정산도 양수 입력 후 차감됩니다.')
            if manual_cash:
                result.setdefault('manual_unpaid',{})[em]=None if v is None else int(v)
            else:result['entries'][em][key]=None if v is None else int(v)
        next(p for p in result['people'] if p['em']==em)['complete']=False
    result['updated_at']=now()
    return rebuild(result)

def configure(doc,config):
    if doc.get('status')=='확정':raise ValueError('확정된 정산의 설정은 수정할 수 없습니다.')
    config=with_ochi_pickup_rates(doc['branch'],config)
    validate_config(config);before=doc['config']
    if config['pickup_mode']!=default_config(doc['branch'])['pickup_mode']:raise ValueError('화순은 단일 집하, 오치는 저단가·고단가 집하를 사용합니다.')
    if before['pickup_mode']!=config['pickup_mode'] and any(any(v not in (None,0) for k,v in e.items() if k in ('pickup_amount','pickup_low','pickup_high')) for e in doc['entries'].values()):
        raise ValueError('집하금액이 입력되어 있습니다. 금액을 확인·정리한 뒤 집하 체계를 변경하세요.')
    removed=set(fields(before))-set(fields(config))
    if config['items']['return_pickup']['enabled'] and return_pickup_mode(config)=='unit':
        removed.discard('return_pickup_amount')
    if any(any(e.get(k) not in (None,0) for k in removed) for e in doc['entries'].values()):raise ValueError('입력 금액이 있는 항목은 사용 해제할 수 없습니다.')
    if before['items']['unpaid']['enabled'] and not config['items']['unpaid']['enabled'] and any(unpaid_input(doc,p['em']) for p in doc['people']):raise ValueError('불러온 미입금액이 있어 해당 항목을 해제할 수 없습니다.')
    result=copy.deepcopy(doc);result['config']=copy.deepcopy(config)
    for p in result['people']:p['complete']=False
    result.pop('cash_signature',None);result['updated_at']=now()
    return rebuild(result)

def load_cash(doc,report,as_of=None):
    if doc.get('status')=='확정':raise ValueError('확정된 정산은 수정할 수 없습니다.')
    from datetime import date
    from monthly_settlement import month_end
    as_of=as_of or month_end(doc['period'])
    if date.fromisoformat(as_of).isoformat()!=as_of or as_of[:7]!=doc['period']:raise ValueError('미입금 기준일은 정산월 안에서 선택하세요.')
    result=sync(doc,report);result['cash_as_of']=as_of;balances={r['EM번호']:int(r['누적 잔액']) for r in report['summary']}
    if not result['config']['items']['unpaid']['enabled'] and any(balances.values()):raise ValueError('잔액이 있습니다. 설정에서 미입금액을 사용하도록 지정하세요.')
    result['cash_loaded']={p['em']:balances.get(p['em'],0) for p in result['people']}
    result['cash_balances']=dict(result['cash_loaded']);result['cash_signature']=signature(report['summary'])
    result['cash_checked_at']=now()
    for p in result['people']:p['complete']=False
    return rebuild(result)

def complete(doc,em):
    if doc.get('status')=='확정':raise ValueError('확정된 정산은 수정할 수 없습니다.')
    result=copy.deepcopy(doc)
    for k in fields(result['config']):
        if k=='return_pickup_amount' and k not in result['entries'][em]:continue
        if result['entries'][em].get(k) is None:result['entries'][em][k]=0
    if result['config']['items']['unpaid']['enabled'] and unpaid_input(result,em) is None:result.setdefault('manual_unpaid',{})[em]=0
    next(p for p in result['people'] if p['em']==em)['complete']=True
    return rebuild(result)

def complete_all(doc):
    """Mark the whole monthly roster complete without replacing entered values."""
    if doc.get('status')=='확정':raise ValueError('확정된 정산은 수정할 수 없습니다.')
    result=copy.deepcopy(doc)
    for person in result['people']:
        entry = result['entries'][person['em']]
        for key in fields(result['config']):
            if key=='return_pickup_amount' and key not in entry:continue
            if entry.get(key) is None:
                entry[key]=0
        if result['config']['items']['unpaid']['enabled'] and unpaid_input(result,person['em']) is None:result.setdefault('manual_unpaid',{})[person['em']]=0
        person['complete']=True
    return rebuild(result)


def completion_errors(doc):
    errors=[]
    try:validate_config(doc['config'],True)
    except ValueError as exc:errors.append(str(exc))
    errors.extend(p['name']+' 입력을 완료하세요.' for p in doc['people'] if state(doc,p)!='완료')
    if not doc.get('cash_signature'):errors.append('기준일 미입금액을 불러오세요.')
    return errors

def rebuild(doc, *, preserve_saved_method=False):
    """Adapter to existing immutable snapshots and daily opening calculations."""
    result=copy.deepcopy(doc);validate_config(result['config']);cells={'L3':750};c=result['config']
    if result.get('status')!='확정' and not preserve_saved_method:
        result['truncate_items_to_tens']=True
        if result['branch']=='화순':
            result['post_deduction_payments']=True
            c['items'].setdefault('additional_fee', {'enabled':True,'show':True,'input':True})
    additions_formula = '+P{row}' if result.get('post_deduction_payments') else ''
    net_adjustment = '-1' if c.get('deduct_one_won') else ''
    for p in result['people']:
        r=p['row'];em=p['em'];e=result['entries'][em];v=amount(result,em)
        x={k:0 for k in COLUMNS}
        x.update(B=e.get('pickup_low') or e.get('pickup_amount') or 0,C=e.get('pickup_high') or 0,D=e.get('pickup_count') or 0,
            E=v['pickup_base'],F=v['pickup_extra'],G=-v['resettlement'],H=v['pickup'],I=e.get('return_pickup_count') or 0,
            J=v['return_pickup'],K=sum(e.get(k+'_count') or 0 for k in ('delivery',*DELIVERY_ZONES)),L=v['delivery'],M=e.get('return_delivery_count') or 0,N=v['return_delivery'],
            P=v['helper']+v['advertising'],Q=v['gross'],R=v['unpaid'],S=v['invoice'],T=v['claim'],U=v['registration'],V=v['plate'],W=v['other'],X=v['penalty'],Y=v['shared_claim'])
        for col,value in x.items():cells[f'{col}{r}']=value
        cells[f'AF{r}']=v['resettlement']
        cells[f'Z{r}']=f'=SUM(R{r}:Y{r})+AF{r}'
        net_formula = f'Q{r}-Z{r}{additions_formula.format(row=r)}'
        if not result.get('truncate_items_to_tens'):
            net_formula = f'ROUND({net_formula},{0 if c["rounding"]==1 else -1})'
        cells[f'AA{r}']=f'={net_formula}{net_adjustment}'
    result['cells']=cells;return result

def validate_document(doc):
    row_ids=[p['row'] for p in doc['people']]
    if len(set(row_ids))!=len(row_ids) or any(type(r) is not int or not 4<=r<=250 for r in row_ids):raise ValueError('직원 참조 행을 확인하세요.')
    if len({p['em'] for p in doc['people']})!=len(doc['people']):raise ValueError('직원번호가 중복되었습니다.')
    if set(doc['entries'])!={p['em'] for p in doc['people']}:raise ValueError('직원 입력 자료를 확인하세요.')
    for em,value in doc.get('cash_loaded',{}).items():
        if em not in doc['entries'] or type(value) is not int or abs(value)>9_000_000_000_000_000:raise ValueError('불러온 잔액을 확인하세요.')
    for em,value in doc.get('manual_unpaid',{}).items():
        if em not in doc['entries'] or (value is not None and (type(value) is not int or abs(value)>9_000_000_000_000_000)):raise ValueError('수기 미입금액을 확인하세요.')
    for e in doc['entries'].values():
        if set(e)-set(FIELDS) or (set(FIELDS)-{'return_pickup_amount','additional_fee'}-{k+'_count' for k in DELIVERY_ZONES})-set(e):raise ValueError('입력 항목을 확인하세요.')
        for value in e.values():
            if value is not None and (type(value) is not int or value<0 or value>9_000_000_000_000_000):raise ValueError('입력 값 범위를 확인하세요.')
    expected=rebuild(doc, preserve_saved_method=True)
    if expected['cells']!=doc['cells']:raise ValueError('계산 결과가 입력값과 다릅니다. 다시 계산하세요.')
