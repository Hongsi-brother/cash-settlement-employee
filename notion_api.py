"""Notion 2026-03-11 REST client. No secrets or response bodies in errors."""
import calendar
from datetime import date as Date
import re
import threading
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
import json

API = 'https://api.notion.com/v1'
VERSION = '2026-03-11'
EMPLOYEE_SCHEMA = {'성명':'title', 'EM번호':'rich_text', '사용여부':'checkbox'}
SETTLEMENT_SCHEMA = {'정산명':'title','날짜':'date','EM':'rich_text','EM번호':'rich_text',
    '선불':'number','착불':'number','공제건수':'number','공제금액':'number',
    '합계':'formula','완료여부':'checkbox','특이사항':'rich_text','정산키':'rich_text'}
_LOCK = threading.Lock()
_UNCERTAIN = set()
_EMPLOYEE_UNCERTAIN = set()

class NotionError(RuntimeError):
    pass

from monthly_api import MonthlyMixin

class NotionClient(MonthlyMixin):
    def __init__(self, token, settlement_data_source, employee_data_source):
        self.token = token
        self.settlement = self.normalize_id(settlement_data_source)
        self.employee = self.normalize_id(employee_data_source)

    @staticmethod
    def normalize_id(value):
        ids = re.findall(r'[a-fA-F0-9]{32}', str(value).replace('-', ''))
        if len(ids) != 1:
            raise NotionError('DB ID 또는 데이터 원본 ID를 확인해주세요. 보기 ID가 포함된 URL 대신 ID만 입력하세요.')
        return ids[0].lower()

    def request(self, method, path, payload=None):
        # Page creation is never automatically retried: a timeout may mean it was saved.
        creating = method == 'POST' and path == '/pages'
        for attempt in range(1 if creating else 4):
            req = Request(API + path,
                data=json.dumps(payload).encode() if payload is not None else None,
                headers={'Authorization':f'Bearer {self.token}', 'Notion-Version':VERSION,
                         'Content-Type':'application/json'}, method=method)
            try:
                with urlopen(req, timeout=25) as response:
                    return json.load(response)
            except HTTPError as exc:
                status = exc.code
                if not creating and status in (429,500,502,503,504) and attempt < 3:
                    try: delay = float(exc.headers.get('Retry-After', 2**attempt))
                    except (ValueError, TypeError): delay = 2**attempt
                    time.sleep(min(max(delay, 0.4), 10))
                    continue
                raise NotionError(f'노션 요청 실패(HTTP {status}). 권한·설정을 확인하세요. 생성 요청 실패 시 저장 여부를 먼저 확인하세요.') from None
            except (URLError, TimeoutError, OSError, ValueError):
                if not creating and attempt < 3:
                    time.sleep(2**attempt)
                    continue
                raise NotionError('노션 응답을 확인하지 못했습니다. 생성 요청이면 실제 저장되었을 수 있습니다.') from None

    def resolve(self, identifier):
        try:
            data = self.request('GET', f'/data_sources/{identifier}')
            return identifier, data['properties']
        except NotionError:
            data = self.request('GET', f'/databases/{identifier}')
            sources = data.get('data_sources', [])
            if len(sources) != 1:
                raise NotionError('DB에 데이터 원본이 여러 개입니다. 사용할 데이터 원본 ID를 설정하세요.')
            ds = self.normalize_id(sources[0]['id'])
            return ds, self.request('GET', f'/data_sources/{ds}')['properties']

    def ensure_schema(self):
        self.employee, emp = self.resolve(self.employee)
        self.settlement, settled = self.resolve(self.settlement)
        self._monthly_relation = settled.get('월별정산',{}).get('relation',{})
        for label, got, want in [('직원 관리',emp,EMPLOYEE_SCHEMA), ('일일 정산',settled,SETTLEMENT_SCHEMA)]:
            errors = [f'{field}({kind})' for field,kind in want.items() if got.get(field,{}).get('type') != kind]
            if errors:
                raise NotionError(f'{label} DB에서 속성 이름과 유형을 확인하세요: ' + ', '.join(errors))
        employee_additions = {}
        for name, kind in (('시작잔액','number'),('잔액기준일','date')):
            if name not in emp: employee_additions[name] = {kind:{}}
            elif emp[name].get('type') != kind: raise NotionError(f'직원 DB의 {name} 속성 유형을 확인하세요.')
        if employee_additions: self.request('PATCH',f'/data_sources/{self.employee}',{'properties':employee_additions})
        additions = {}
        if '선착불정정이력' not in settled:additions['선착불정정이력']={'rich_text':{}}
        elif settled['선착불정정이력'].get('type')!='rich_text':raise NotionError('선착불정정이력 속성은 텍스트여야 합니다.')
        if '정산마감' not in settled: additions['정산마감'] = {'checkbox':{}}
        elif settled['정산마감'].get('type') != 'checkbox': raise NotionError('정산마감 속성은 체크박스여야 합니다.')
        if '입금금액' not in settled: additions['입금금액'] = {'number':{'format':'number'}}
        elif settled['입금금액'].get('type') != 'number': raise NotionError('입금금액 속성은 숫자여야 합니다.')
        if '미입금금액' not in settled:
            additions['미입금금액'] = {'formula':{'expression':'prop("합계") - prop("입금금액")'}}
        elif settled['미입금금액'].get('type') != 'formula': raise NotionError('미입금금액 속성은 수식이어야 합니다.')
        if additions: self.request('PATCH',f'/data_sources/{self.settlement}',{'properties':additions})
        expr = settled['합계'].get('formula',{}).get('expression','')
        compact = re.sub(r'\s+', '', expr)
        if compact != 'prop("선불")+prop("착불")-prop("공제금액")':
            raise NotionError('합계 수식을 확인하세요: prop("선불") + prop("착불") - prop("공제금액")')

    def query_all(self, ds, filter_=None):
        results = []; cursor = None; seen = set()
        while True:
            payload = {'page_size':100}
            if filter_ is not None: payload['filter'] = filter_
            if cursor: payload['start_cursor'] = cursor
            data = self.request('POST', f'/data_sources/{ds}/query', payload)
            results.extend(data.get('results', []))
            if not data.get('has_more'): return results
            cursor = data.get('next_cursor')
            if not cursor or cursor in seen: raise NotionError('노션 조회 커서 오류')
            seen.add(cursor)

    @staticmethod
    def plain(prop):
        return ''.join(x.get('plain_text',x.get('text',{}).get('content','')) for x in prop.get('rich_text',prop.get('title',[])))

    def employees(self):
        result = {}
        for record in self.query_all(self.employee):
            p = record.get('properties',{})
            if not p.get('사용여부',{}).get('checkbox',False): continue
            key = self.plain(p.get('EM번호',{})).strip()
            name = self.plain(p.get('성명',{})).strip()
            if not re.fullmatch(r'\d{5,12}', key) or not name:
                raise NotionError('직원 관리 DB의 성명·EM번호를 확인하세요. EM번호는 숫자 5~12자리입니다.')
            if key in result: raise NotionError('직원 관리 DB에 중복 EM번호가 있습니다.')
            result[key] = name
        if not result: raise NotionError('사용여부가 체크된 직원이 없습니다.')
        return result

    def employee_plan(self, rows):
        """Read all staff, including inactive records; never write during preview."""
        registered = {}; active = {}; new = []; differences = []
        for record in self.query_all(self.employee):
            p = record.get('properties',{})
            em = self.plain(p.get('EM번호',{})).strip()
            name = self.plain(p.get('성명',{})).strip()
            if not re.fullmatch(r'\d{5,12}', em) or not name:
                raise NotionError('직원 관리 DB의 성명·EM번호를 확인하세요.')
            if em in registered: raise NotionError('직원 관리 DB에 중복 EM번호가 있습니다.')
            enabled = p.get('사용여부',{}).get('checkbox',False)
            registered[em] = (name, enabled)
            if enabled: active[em] = name
        for row in rows:
            em, name = row['EM번호'], row['EM']
            if em in registered:
                saved_name, enabled = registered[em]
                if not enabled:
                    raise NotionError(f'사용 중지 직원 {saved_name} ({em})의 실적이 있습니다. 직원 관리에서 확인하세요.')
                if saved_name != name:
                    differences.append({'EM번호':em, '엑셀 성명':name, '사용할 성명':saved_name})
            else:
                marker = (self.employee, em)
                if marker in _EMPLOYEE_UNCERTAIN:
                    raise NotionError('이전 직원 등록 결과가 불확실합니다. 중복 방지를 위해 관리자 확인이 필요합니다.')
                new.append({'성명':name, 'EM번호':em})
                active[em] = name
        return active, new, differences

    def register_employees(self, new):
        for row in new:
            marker = (self.employee, row['EM번호'])
            _EMPLOYEE_UNCERTAIN.add(marker)
            page = self.request('POST','/pages',{
                'parent':{'type':'data_source_id','data_source_id':self.employee},
                'properties':{'성명':{'title':[{'type':'text','text':{'content':row['성명']}}]},
                    'EM번호':self.rt(row['EM번호']), '사용여부':{'checkbox':True}}})
            if not page.get('id'): raise NotionError('직원 등록 결과 확인 실패. 노션에서 확인하세요.')
            time.sleep(.35)
            # Re-read the staff DB before settlement writes; detects duplicate or missing staff.
            active, remaining, _ = self.employee_plan([{'EM번호':row['EM번호'],'EM':row['성명']}])
            if remaining or active.get(row['EM번호']) != row['성명']:
                raise NotionError('직원 등록 결과가 아직 확인되지 않습니다. 관리자 확인이 필요합니다.')
            _EMPLOYEE_UNCERTAIN.discard(marker)

    def existing(self, day):
        result = {}
        for page in self.query_all(self.settlement, {'property':'날짜','date':{'equals':day}}):
            props = page.get('properties',{})
            key = self.plain(props.get('정산키',{})).strip()
            em = self.plain(props.get('EM번호',{})).strip()
            if key != f'{day}|{em}' or not em:
                raise NotionError('기존 정산의 정산키·날짜·EM번호가 일치하지 않습니다. 관리자 확인이 필요합니다.')
            if key in result: raise NotionError('중복 정산키가 있습니다. 관리자 확인이 필요합니다.')
            result[key] = page
        return result

    @staticmethod
    def rt(text):
        text = str(text)
        if len(text) > 180000: raise NotionError('저장할 텍스트가 너무 깁니다.')
        return {'rich_text':[{'type':'text','text':{'content':text[i:i+2000]}} for i in range(0,len(text),2000)]}

    def payload(self, row):
        return {'정산명':{'title':[{'type':'text','text':{'content':f'{row["날짜"]} {row["EM"]}'}}]},
            '날짜':{'date':{'start':row['날짜']}},'EM':self.rt(row['EM']),
            'EM번호':self.rt(row['EM번호']),'선불':{'number':row['선불']},
            '착불':{'number':row['착불']},'정산키':self.rt(row['정산키'])}

    def save_validated(self, blobs, names, day):
        from settlement import prepare_settlement, reconcile, validate_filenames, FormatError
        # All checks are repeated within the write path; never trust an old preview.
        if not _LOCK.acquire(blocking=False):
            raise NotionError('다른 저장 작업이 진행 중입니다. 잠시 후 다시 시도하세요.')
        try:
            self.ensure_schema()
            self.assert_day_open(day)
            validate_filenames(names, day)
            raw, _, valid = reconcile(*blobs, day)
            if not valid: raise FormatError('건수 또는 금액이 수납현황과 다릅니다. 저장할 수 없습니다.')
            employees, new, _ = self.employee_plan(raw)
            rows, checks = prepare_settlement(blobs, names, day, employees)
            existing = self.existing(day)
            if set(existing) - {r['정산키'] for r in rows}:
                raise NotionError('기존 정산에 현재 대상에서 빠진 직원이 있습니다. 직원 사용여부를 확인하세요.')
            self.register_employees(new)
            return self._upsert(rows, day)
        finally:
            _LOCK.release()

    def _upsert(self, rows, day):
        existing = self.existing(day)
        keys = [r['정산키'] for r in rows]
        if len(set(keys)) != len(keys) or any(r['날짜'] != day for r in rows):
            raise NotionError('저장 대상 날짜 또는 정산키 오류')
        if set(existing) - set(keys):
            raise NotionError('기존 정산에 현재 대상에서 빠진 직원이 있습니다. 직원 사용여부를 확인하세요.')
        for key in keys:
            marker = (self.settlement, key)
            if marker in _UNCERTAIN and key not in existing:
                raise NotionError('이전 생성 요청의 저장 여부가 불확실합니다. 중복 방지를 위해 중단합니다. 관리자가 노션을 확인해주세요.')
        for row in rows:
            page=existing.get(row['정산키'])
            if not page:continue
            props=page['properties']
            for field in {e['항목'] for e in self.correction_events(props)}:
                current=props[field]['number'] or 0
                if current!=row[field]:
                    raise NotionError(f"{row['EM']} {field} 정정 기록이 있습니다. 현재 {current:,}원, 업로드 {row[field]:,}원입니다. 원본을 확인하세요.")
        created = updated = 0
        for row in rows:
            key = row['정산키']; props = self.payload(row)
            marker = (self.settlement, key)
            if key in existing:
                previous = existing[key]['properties']
                props['완료여부'] = {'checkbox': row['선불'] + row['착불'] - (previous.get('공제금액',{}).get('number') or 0) == (previous.get('입금금액',{}).get('number') or 0)}
                self.request('PATCH',f'/pages/{existing[key]["id"]}',{'properties':props})
                _UNCERTAIN.discard(marker)
                updated += 1
            else:
                props.update({'입금금액':{'number':0},'공제건수':{'number':0},'공제금액':{'number':0},
                              '완료여부':{'checkbox':row['선불']+row['착불']==0},'특이사항':self.rt('')})
                _UNCERTAIN.add(marker)
                page = self.request('POST','/pages',{'parent':{'type':'data_source_id','data_source_id':self.settlement},'properties':props})
                if not page.get('id'): raise NotionError('생성 결과 확인 실패. 노션에서 저장 여부를 확인하세요.')
                _UNCERTAIN.discard(marker)
                existing[key] = page
                created += 1
            time.sleep(.35)
        verified = self.existing(day)
        for row in rows:
            page = verified.get(row['정산키'])
            if not page: raise NotionError('저장 후 조회에서 누락된 정산이 있습니다. 잠시 후 같은 파일로 확인하세요.')
            p = page['properties']
            if any(p.get(k,{}).get('number') != row[k] for k in ('선불','착불')):
                raise NotionError('저장 후 금액 검증 실패. 노션을 확인하세요.')
        return created, updated

    def correction_events(self, properties):
        raw=self.plain(properties.get('선착불정정이력',{}))
        try:
            events=json.loads(raw) if raw else []
            if not isinstance(events,list) or any(e['항목'] not in ('선불','착불') for e in events):
                raise ValueError()
            return events
        except (ValueError,KeyError,TypeError):
            raise NotionError('선착불 정정 이력을 확인하세요.') from None

    def correct_sales(self,day,edits,snapshots):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        with _LOCK:
            self.ensure_schema()
            self.assert_day_open(day)
            pages=self.existing(day)
            writes=[]
            for key,values in edits.items():
                if not values or any(k not in ('선불','착불') or type(v)!=int or not 0<=v<=9_000_000_000_000_000 for k,v in values.items()):
                    raise NotionError('선불·착불 금액을 확인하세요.')
                page=pages.get(key)
                original=snapshots.get(key)
                if not page or not original or page['id']!=original['id']:
                    raise NotionError('정산 자료를 다시 조회하세요.')
                props=page['properties']
                events=self.correction_events(props)
                sales={k:props[k]['number'] or 0 for k in ('선불','착불')}
                if all(sales[k]==v for k,v in values.items()):continue
                if page.get('last_edited_time')!=original.get('last_edited_time') or any(sales[k]!=(original['properties'][k]['number'] or 0) for k in sales):
                    raise NotionError('다른 수정이 반영되었습니다. 닫고 다시 조회하세요.')
                at=datetime.now(ZoneInfo('Asia/Seoul')).isoformat(timespec='seconds')
                for field,value in values.items():
                    events.append({'정산일':day,'정산키':key,'항목':field,'기준':'일합계','변경전':sales[field],'변경후':value,'정정후합계':value,'처리시각':at})
                sales.update(values)
                done=sum(sales.values())-(props['공제금액']['number'] or 0)==(props.get('입금금액',{}).get('number') or 0)
                payload={k:{'number':v} for k,v in values.items()}
                payload.update({'완료여부':{'checkbox':done},'선착불정정이력':self.rt(json.dumps(events,ensure_ascii=False))})
                writes.append((page['id'],payload))
            for page_id,payload in writes:
                self.request('PATCH',f'/pages/{page_id}',{'properties':payload})

    def ensure_transfer_schema(self):
        self.ensure_schema()
        _, props = self.resolve(self.settlement)
        if '이관설정' not in props:
            self.request('PATCH', f'/data_sources/{self.settlement}', {'properties':{'이관설정':{'rich_text':{}}}})
        elif props['이관설정'].get('type') != 'rich_text':
            raise NotionError('이관설정 속성은 텍스트여야 합니다.')

    def transfer_snapshot(self, page):
        p = page['properties']
        return {'sales':{f:p.get(f,{}).get('number') or 0 for f in ('선불','착불')},
                'rule':self.plain(p.get('이관설정',{}))}

    def save_transfer(self, day, source_em, target_em, fields, expected):
        from transfers import decode_rule, FIELDS, transfer_events
        from datetime import datetime
        from zoneinfo import ZoneInfo
        import uuid
        if not _LOCK.acquire(blocking=False):
            raise NotionError('다른 저장 작업이 진행 중입니다. 잠시 후 다시 시도하세요.')
        try:
            self.ensure_schema()
            self.assert_day_open(day)
            self.ensure_transfer_schema()
            pages = self.existing(day)
            source = pages.get(f'{day}|{source_em}')
            if not source or self.transfer_snapshot(source) != expected:
                raise NotionError('정산 또는 이관설정이 변경됐습니다. 닫고 새로고침 후 다시 확인하세요.')
            old = decode_rule(expected['rule'])
            if len(set(fields)) != len(fields) or any(f not in FIELDS for f in fields):
                raise NotionError('선불·착불 항목을 확인하세요.')
            if old.get('fields') and fields:
                raise NotionError('이미 이관된 내역입니다. 변경하려면 먼저 이관을 취소하세요.')
            if not fields:
                if not old.get('fields'): raise NotionError('취소할 이관이 없습니다.')
                target_em = old['to']
            staff = self.employees()
            if source_em == target_em or (fields and (source_em not in staff or target_em not in staff)):
                raise NotionError('동일 지점의 서로 다른 사용 중 직원을 선택하세요.')
            for page in pages.values():
                rule = decode_rule(self.plain(page['properties'].get('이관설정',{})))
                em = self.plain(page['properties'].get('EM번호',{}))
                if fields and rule.get('fields') and (em == target_em or rule.get('to') == source_em):
                    raise NotionError('연속·순환 이관은 지원하지 않습니다. 기존 이관부터 취소하세요.')
            source_name = self.plain(source['properties'].get('EM',{}))
            target = pages.get(f'{day}|{target_em}')
            target_name = staff.get(target_em) or (self.plain(target['properties'].get('EM',{})) if target else '')
            if not target_name: raise NotionError('받는 직원 정보를 확인하세요.')
            marker = '이관-' + uuid.uuid4().hex[:12]
            selected = fields or old['fields']
            at = datetime.now(ZoneInfo('Asia/Seoul')).strftime('%Y-%m-%d %H:%M')
            if not target:
                key = f'{day}|{target_em}'; uncertain = (self.settlement,key)
                if uncertain in _UNCERTAIN:
                    raise NotionError('이전 생성 결과가 불확실합니다. 노션에서 대상 내역을 확인하세요.')
                props = self.payload({'날짜':day,'EM':target_name,'EM번호':target_em,'선불':0,'착불':0,'정산키':key})
                props.update({f:{'number':0} for f in ('공제건수','공제금액','입금금액')})
                _UNCERTAIN.add(uncertain)
                self.request('POST','/pages',{'parent':{'type':'data_source_id','data_source_id':self.settlement},'properties':props})
                target = self.existing(day).get(key)
                if not target: raise NotionError('이관 대상 생성 여부를 확인하지 못했습니다.')
                _UNCERTAIN.discard(uncertain)
            events = transfer_events({'_transfer':old,'날짜':day,'EM번호':source_em,'성명':source_name,
                                      **expected['sales']}, staff)
            event = {'id':marker,'day':day,'source':source_em,'source_name':source_name,
                     'target':target_em,'target_name':target_name,'fields':list(selected),
                     'amounts':{f:expected['sales'][f] for f in selected},
                     'action':'transfer' if fields else 'cancel','at':at,'undoes':old.get('id','') if not fields else ''}
            events.append(event)
            rule = {'day':day,'to':target_em,'fields':list(fields),'id':marker,'events':events}
            self.request('PATCH',f'/pages/{source["id"]}',{'properties':{'이관설정':self.rt(json.dumps(rule,ensure_ascii=False))}})
            return '담당 이관을 저장했습니다.' if fields else '담당 이관을 취소했습니다.'
        except (ValueError,TypeError,KeyError):
            raise NotionError('이관설정 형식을 확인하세요.') from None
        finally:
            _LOCK.release()

    def monthly(self, year, month, include_prior=False):
        start = Date(year,month,1).isoformat()
        end = Date(year,month,calendar.monthrange(year,month)[1]).isoformat()
        filters = [{'property':'날짜','date':{'on_or_before':end}}]
        if not include_prior: filters.append({'property':'날짜','date':{'on_or_after':start}})
        pages = self.query_all(self.settlement, {'and':filters})
        rows = []; keys = set()
        for page in pages:
            p = page['properties']
            key = self.plain(p.get('정산키',{}))
            if not key or key in keys: raise NotionError('월별 내역에 누락 또는 중복 정산키가 있습니다.')
            keys.add(key)
            row = {'_page_id':page['id'], '날짜':(p.get('날짜',{}).get('date') or {}).get('start',''),
                   '성명':self.plain(p.get('EM',{})),'EM번호':self.plain(p.get('EM번호',{}))}
            for k in ('선불','착불','공제건수','공제금액','입금금액'):
                row[k] = p.get(k,{}).get('number') or 0
            row['합계'] = row['선불'] + row['착불'] - row['공제금액']
            if p.get('환상평가',{}).get('type') == 'number':
                row['환상평가'] = p['환상평가'].get('number')
            from transfers import decode_rule
            try:
                row['_transfer'] = decode_rule(self.plain(p.get('이관설정',{})))
            except (ValueError,TypeError):
                raise NotionError('이관설정 형식을 확인하세요.') from None
            row['정산마감'] = p.get('정산마감',{}).get('checkbox',False)
            row['_stored_done'] = p.get('완료여부',{}).get('checkbox',False)
            row['미입금금액'] = row['합계'] - row['입금금액']
            row['완료여부'] = row['_stored_done']
            row['특이사항'] = self.plain(p.get('특이사항',{}))
            rows.append(row)
        return sorted(rows,key=lambda r:(r['날짜'],r['성명'],r['EM번호']))


    def ledger_report(self, year, month, as_of=None):
        from monthly_settlement import adjusted_openings
        from settlement import employee_ledger

        from ledger_inputs import load_ledger_inputs

        openings, transferred, documents = load_ledger_inputs(self, year, month)
        openings = adjusted_openings(openings, documents, f'{year:04d}-{month:02d}-01')
        return employee_ledger(transferred,year,month,openings,as_of=as_of)

    def save_deductions(self, changes):
        """Patch manual fields after verifying the target and original values."""
        from decimal import Decimal, InvalidOperation
        if not _LOCK.acquire(blocking=False):
            raise NotionError('다른 저장 작업이 진행 중입니다. 잠시 후 다시 시도하세요.')
        try:
            self.ensure_schema()
            financial_days = [change['날짜'] for change in changes if any(field in change for field in ('공제건수','공제금액','입금금액'))]
            if financial_days:
                self.assert_day_open(min(financial_days))
            updates = []; seen = set()
            for change in changes:
                page_id = self.normalize_id(change['_page_id'])
                if page_id in seen: raise NotionError('중복 수정 대상입니다.')
                seen.add(page_id)
                values = {}
                number_fields = ('공제건수', '공제금액')
                if '입금금액' in change:
                    number_fields += ('입금금액',)
                elif any(field in change for field in ('특이사항','정산마감')) and not any(field in change for field in number_fields):
                    number_fields = ()
                for field in number_fields:
                    try:
                        value = Decimal(str(change[field]))
                        if not value.is_finite() or value < 0 or value != value.to_integral_value():
                            raise ValueError()
                        values[field] = int(value)
                        if values[field] > 9_000_000_000_000_000: raise ValueError()
                    except (InvalidOperation, ValueError, TypeError, OverflowError):
                        raise NotionError('공제건수와 공제금액은 0 이상의 정수로 입력하세요.') from None
                page = self.request('GET', f'/pages/{page_id}')
                parent = page.get('parent',{}).get('data_source_id','').replace('-','').lower()
                if parent != self.settlement or page.get('in_trash',False):
                    raise NotionError('수정할 정산 페이지의 DB 또는 상태가 올바르지 않습니다.')
                props = page['properties']
                actual_day = (props.get('날짜',{}).get('date') or {}).get('start','')
                if actual_day != change['날짜'] or self.plain(props.get('EM번호',{})) != change['EM번호']:
                    raise NotionError('수정 대상의 날짜 또는 직원번호가 변경됐습니다. 새로고침하세요.')
                if self.plain(props.get('정산키',{})) != f'{actual_day}|{change["EM번호"]}':
                    raise NotionError('수정 대상 정산키가 올바르지 않습니다.')
                current = {f:props.get(f,{}).get('number') or 0 for f in number_fields}
                if '입금금액' in change:
                    current['입금금액'] = props.get('입금금액',{}).get('number') or 0
                    if any((props.get(f,{}).get('number') or 0) != change['base'][f] for f in ('선불','착불')):
                        raise NotionError('선불·착불이 변경됐습니다. 새로고침 후 다시 수정하세요.')
                for field, kind in (('완료여부','checkbox'),('정산마감','checkbox'),('특이사항','rich_text')):
                    if field in change:
                        value = change[field]
                        if (kind == 'checkbox' and type(value) is not bool) or (field == '특이사항' and (not isinstance(value,str) or len(value)>2000)):
                            raise NotionError('완료여부는 체크로, 특이사항은 2,000자 이내로 입력하세요.')
                        values[field] = value
                        current[field] = props.get(field,{}).get('checkbox',False) if kind == 'checkbox' else self.plain(props.get(field,{}))
                if '입금금액' in change:
                    current.pop('완료여부',None)
                if current != change['original']:
                    raise NotionError('노션 또는 다른 화면에서 입력값이 변경됐습니다. 새로고침 후 다시 수정하세요.')
                if current != values:
                    updates.append((page_id,values))
            for page_id,values in updates:
                self.request('PATCH', f'/pages/{page_id}', {'properties':{f:({'checkbox':v} if f in ('완료여부','정산마감') else self.rt(v) if f == '특이사항' else {'number':v}) for f,v in values.items()}})
                time.sleep(.35)
                page = self.request('GET', f'/pages/{page_id}')
                if any((self.plain(page.get('properties',{}).get(f,{})) if f == '특이사항' else page.get('properties',{}).get(f,{}).get('checkbox' if f in ('완료여부','정산마감') else 'number')) != value for f,value in values.items()):
                    raise NotionError('저장 결과가 일치하지 않습니다. 새로고침하여 확인하세요.')
            return len(updates)
        finally:
            _LOCK.release()

    def reset_day(self, day, mode, originals):
        """Reset a complete day after matching the displayed snapshot; trash is recoverable."""
        if mode not in ('deductions', 'manual', 'delete'):
            raise NotionError('초기화 종류가 올바르지 않습니다.')
        try:
            if Date.fromisoformat(day).isoformat() != day: raise ValueError()
        except (ValueError, TypeError):
            raise NotionError('초기화 날짜가 올바르지 않습니다.') from None
        if not originals or any(r.get('날짜') != day for r in originals):
            raise NotionError('초기화 대상 날짜를 확인하세요.')
        if not _LOCK.acquire(blocking=False):
            raise NotionError('다른 저장 작업이 진행 중입니다. 잠시 후 다시 시도하세요.')
        try:
            self.ensure_schema()
            self.assert_day_open(day)
            pages = list(self.existing(day).values())
            expected = {self.normalize_id(r['_page_id']):r for r in originals}
            if len(expected) != len(originals) or set(expected) != {self.normalize_id(p['id']) for p in pages}:
                raise NotionError('해당 날짜의 직원 목록이 변경됐습니다. 새로고침 후 다시 확인하세요.')
            def check(page):
                pid = self.normalize_id(page['id']); old = expected[pid]; p = page['properties']
                if page.get('in_trash') or self.normalize_id(page.get('parent',{}).get('data_source_id','')) != self.settlement:
                    raise NotionError('초기화 대상 DB 또는 상태가 변경됐습니다.')
                current = {'날짜':(p.get('날짜',{}).get('date') or {}).get('start',''),
                           'EM번호':self.plain(p.get('EM번호',{})),
                           '성명':self.plain(p.get('EM',{})),
                           '완료여부':p.get('완료여부',{}).get('checkbox',False),
                           '특이사항':self.plain(p.get('특이사항',{}))}
                current.update({f:p.get(f,{}).get('number') or 0 for f in ('선불','착불','공제건수','공제금액','입금금액')})
                if any((old.get('_stored_done',old.get(f)) if f == '완료여부' else old.get(f)) != v for f,v in current.items()) or self.plain(p.get('정산키',{})) != f'{day}|{old["EM번호"]}':
                    raise NotionError('정산 내역이 변경됐습니다. 새로고침 후 다시 확인하세요.')
            for page in pages: check(page)
            props = {'공제건수':{'number':0},'공제금액':{'number':0}}
            if mode == 'manual':
                props.update({'완료여부':{'checkbox':False},'특이사항':{'rich_text':[]}})
            completed = 0
            for page in pages:
                pid = page['id']
                check(self.request('GET',f'/pages/{pid}'))
                payload = {'in_trash':True} if mode == 'delete' else {'properties':props}
                self.request('PATCH',f'/pages/{pid}',payload)
                actual = self.request('GET',f'/pages/{pid}')
                if mode == 'delete':
                    valid = actual.get('in_trash') is True
                else:
                    p = actual['properties']
                    valid = all((p.get(f,{}).get('number') or 0) == 0 for f in ('공제건수','공제금액'))
                    if mode == 'manual':
                        valid = valid and not p.get('완료여부',{}).get('checkbox') and not self.plain(p.get('특이사항',{}))
                if not valid: raise NotionError('초기화 결과 검증 실패. 새로고침으로 확인하세요.')
                completed += 1
            if mode == 'delete' and self.existing(day):
                raise NotionError('해당 날짜에 정산이 남아 있습니다. 새로고침으로 확인하세요.')
            return completed
        finally:
            _LOCK.release()
