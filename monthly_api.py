"""One Notion record per branch/month, atomically containing all employee statements."""
import copy
import json
from datetime import datetime
from zoneinfo import ZoneInfo
from monthly_settlement import signature, evaluate, month_end, finalization_errors

_UNCERTAIN_MONTHS=set()

class MonthlyMixin:
    def monthly_source(self):
        relation=getattr(self,'_monthly_relation',{})
        if not relation:return None
        target=relation.get('data_source_id') or relation.get('database_id')
        if not target:
            from notion_api import NotionError
            raise NotionError('월별정산 연결 대상이 없습니다. 노션 Integration 권한을 확인하세요.')
        if not getattr(self,'_monthly_ds',None):self._monthly_ds=self.resolve(self.normalize_id(target))[0]
        return self._monthly_ds

    def monthly_documents(self):
        ds=self.monthly_source()
        if not ds:return []
        from notion_api import NotionError
        result=[];periods=set()
        for page in self.query_all(ds):
            p=page['properties'];raw=self.plain(p.get('정산자료',{}))
            if not raw:raise NotionError('월별정산 자료가 비어 있습니다. 관리자가 확인해야 합니다.')
            try:
                doc=json.loads(raw)
                period=(p.get('정산월',{}).get('date') or {})['start'][:7]
                status=p['상태']['select']['name']
                if doc['period']!=period or doc['settlement_source']!=self.settlement or status!=doc['status'] or period in periods:raise ValueError()
                month_end(period)
                if status=='확정' and (not isinstance(doc.get('cash_balances'),dict) or not doc.get('cash_signature')):raise ValueError()
                evaluate(doc)
                if doc.get('version')==3:
                    from monthly_configured import validate_document
                    validate_document(doc)
            except (ValueError,KeyError,TypeError):raise NotionError('월별정산 자료·지점·중복 여부를 확인하세요.') from None
            periods.add(period);doc['_page_id']=page['id'];doc['_etag']=signature(raw);result.append(doc)
        return sorted(result,key=lambda d:d['period'])

    def assert_day_open(self,day):
        from notion_api import NotionError
        closed=[d['period'] for d in self.monthly_documents() if d['status']=='확정']
        if closed and day[:7]<=max(closed):
            raise NotionError('월별정산이 확정된 기간입니다. 과거 금액 변경은 관리자에게 문의하세요. 메모 수정은 가능합니다.')

    def save_monthly_document(self,doc,expected_etag=None,finalize=False):
        from notion_api import NotionError,_LOCK
        from datetime import date
        if not _LOCK.acquire(blocking=False):raise NotionError('다른 저장 작업이 진행 중입니다.')
        try:
            self.ensure_schema();ds=self.monthly_source()
            if not ds:raise NotionError('월별정산 DB 연결을 확인하세요.')
            current=self.monthly_documents();existing=next((d for d in current if d['period']==doc['period']),None)
            if (existing or {}).get('_etag')!=expected_etag:raise NotionError('다른 화면에서 수정되었습니다. 저장본을 다시 불러오세요.')
            correcting=bool(existing and existing['status']=='확정' and doc.get('_correcting_revision')==existing['revision'] and finalize)
            if existing and existing['status']=='확정' and not correcting:raise NotionError('이미 확정된 정산은 일반 수정할 수 없습니다. 수정 사유를 등록하세요.')
            if any(d['status']=='확정' and d['period']>doc['period'] for d in current):raise NotionError('뒤의 월이 이미 확정되어 있습니다.')
            data=copy.deepcopy({k:v for k,v in doc.items() if not k.startswith('_')})
            month_end(data['period']);output=evaluate(data)
            if not output and (data.get('version')!=3 or finalize):raise NotionError('정산할 담당자가 없습니다.')
            staff={self.plain(p['properties'].get('EM번호',{})):self.plain(p['properties'].get('성명',{})) for p in self.query_all(self.employee)}
            ids=[p.get('em','') for p in data['people']]
            import re
            if any(not re.fullmatch(r'[0-9]{5,12}',em) for em in ids) or len(ids)!=len(set(ids)):raise NotionError('담당자별 EM번호를 5~12자리 숫자로 중복 없이 입력하세요.')
            if any(p['em'] not in staff and not (data.get('version',1)>=2 and p.get('origin')=='직접추가') for p in data['people']):raise NotionError('일일정산 직원의 EM번호를 확인하세요.')
            if any(staff[p['em']] != p['name'] for p in data['people'] if p['em'] in staff):raise NotionError('등록된 직원의 성명이 다릅니다.')
            if data.get('version',1)>=2:
                from monthly_model import required_staff,completion_errors,reconcile_cash
                if data.get('version')==3:
                    from monthly_configured import validate_document
                    validate_document(data)
                elif data['cells'].get('L3')!=750:raise NotionError('배송 단가는 750원만 사용할 수 있습니다.')
                y,m=map(int,data['period'].split('-'));report=self.ledger_report(y,m)
                if set(required_staff(report))-set(ids):raise NotionError('해당 월 일일정산 직원이 누락되었습니다. 대상을 새로고침하세요.')
            if finalize:
                if month_end(data['period'])>=datetime.now(ZoneInfo('Asia/Seoul')).date().isoformat():raise NotionError('해당 월이 끝난 다음 날부터 확정할 수 있습니다.')
                y,m=map(int,data['period'].split('-'));report=self.ledger_report(y,m)
                if data.get('version')==3:
                    from monthly_configured import completion_errors as configured_errors
                    unfinished=configured_errors(data)
                    if unfinished:raise NotionError('\n'.join(unfinished))
                    cutoff=data.get('cash_as_of',month_end(data['period']))
                    if cutoff[:7]!=data['period'] or date.fromisoformat(cutoff).isoformat()!=cutoff:raise NotionError('미입금 기준일을 확인하세요.')
                    report=self.ledger_report(y,m,as_of=cutoff) if data.get('cash_as_of') else report
                    balances={r['EM번호']:int(r['누적 잔액']) for r in report['summary']}
                    expected={em:balances.get(em,0) for em in ids}
                    if data.get('cash_signature')!=signature(report['summary']) or data.get('cash_balances')!=expected or data.get('cash_loaded')!=expected:
                        raise NotionError('기준일 잔액이 변경되었습니다. 다시 불러오세요.')
                    if any(r['실수령액']<0 for r in output):raise NotionError('수수료보다 공제액이 큰 직원이 있습니다. 부족분을 확인하세요.')
                elif data.get('version',1)>=2:
                    unfinished=completion_errors(data)
                    if unfinished:raise NotionError('\n'.join(unfinished))
                    # Recheck manual R and the latest daily balances without replacing any input.
                    reconcile_cash(data,report)
                errors=[] if data.get('version')==3 else finalization_errors(data,report['summary'])
                if errors:raise NotionError('\n'.join(errors))
                if correcting:
                    reason=data.get('correction_reason','').strip()
                    if len(reason)<5:raise NotionError('5자 이상의 수정 사유를 입력하세요.')
                    previous={k:v for k,v in existing.items() if not k.startswith('_') and k!='history'}
                    data['history']=copy.deepcopy(existing.get('history',[]))+[{'at':datetime.now(ZoneInfo('Asia/Seoul')).isoformat(timespec='seconds'),'reason':reason,'revision':existing['revision'],'snapshot':previous}]
                data['confirmed_at']=datetime.now(ZoneInfo('Asia/Seoul')).isoformat(timespec='seconds')
            data['status']='확정' if finalize else '임시저장'
            data['settlement_source']=self.settlement
            data['revision']=(existing or {}).get('revision',0)+1
            raw=json.dumps(data,ensure_ascii=False,separators=(',',':'))
            props={'정산명':{'title':[{'text':{'content':f"{data['branch']} {data['period']} 월별정산"}}]},
                   '정산월':{'date':{'start':data['period']+'-01'}},'상태':{'select':{'name':data['status']}},
                   '정산자료':self.rt(raw),'확정일시':{'date':{'start':data['confirmed_at']}} if finalize else {'date':None}}
            for key in ('총지급수수료','공제합계','실수령액'):props[key]={'number':sum(r[key] for r in output)}
            marker=(ds,data['period'])
            if existing:
                page=self.request('PATCH',f'/pages/{existing["_page_id"]}',{'properties':props})
            else:
                if marker in _UNCERTAIN_MONTHS:raise NotionError('이전 생성 결과가 불확실합니다. 노션에서 월별정산 저장 여부를 확인하세요.')
                _UNCERTAIN_MONTHS.add(marker)
                page=self.request('POST','/pages',{'parent':{'type':'data_source_id','data_source_id':ds},'properties':props})
            saved=self.request('GET',f'/pages/{page["id"]}')
            if self.plain(saved['properties'].get('정산자료',{}))!=raw:raise NotionError('월별정산 저장 결과를 확인하지 못했습니다. 저장본을 다시 불러오세요.')
            _UNCERTAIN_MONTHS.discard(marker)
            data['_page_id']=page['id'];data['_etag']=signature(raw)
            return data
        except (ValueError,KeyError,TypeError) as exc:
            raise NotionError('월별정산 입력·계산식을 확인하세요: '+str(exc)) from None
        finally:_LOCK.release()
