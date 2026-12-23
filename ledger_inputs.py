"""Load ledger data through the existing Notion client interface."""
from datetime import date as Date

def load_ledger_inputs(notion, year, month):
    from notion_api import NotionError

    openings = {}
    for page in notion.query_all(notion.employee):
        p = page['properties']; em = notion.plain(p.get('EM번호',{})).strip()
        if not em or em in openings: raise NotionError('직원 DB의 EM번호 누락·중복을 확인하세요.')
        value = p.get('시작잔액',{}).get('number') or 0
        day = (p.get('잔액기준일',{}).get('date') or {}).get('start','')
        if value and not day: raise NotionError('시작잔액을 입력한 직원의 잔액기준일도 입력하세요.')
        if day:
            try:
                if Date.fromisoformat(day).isoformat() != day: raise ValueError()
            except ValueError: raise NotionError('잔액기준일은 시간 없는 날짜로 입력하세요.') from None
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not float(value).is_integer():
            raise NotionError('시작잔액은 원 단위 정수로 입력하세요.')
        openings[em] = {'성명':notion.plain(p.get('성명',{})), '잔액':value, '날짜':day, '등록일':page.get('created_time','')[:10], '사용여부':p.get('사용여부',{}).get('checkbox',False)}
    from transfers import apply_transfers
    try:
        transferred = apply_transfers(notion.monthly(year,month,include_prior=True))
    except (ValueError,KeyError,TypeError):
        raise NotionError('이관 내역의 대상·설정을 확인하세요.') from None
    return openings, transferred, notion.monthly_documents()
