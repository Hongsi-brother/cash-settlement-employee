"""Employee-facing daily settlement history."""
from collections import deque
from datetime import date, timedelta
from html import escape
import hmac
import re

import streamlit as st

from employee_link_admin import LINK_FIELD, employee_page
from employee_passwords import PASSWORD_FIELD, authenticate_password
from ledger_inputs import load_ledger_inputs
from monthly_settlement import adjusted_openings
from notion_api import NotionError
from settlement import employee_ledger

EMPLOYEE_VIEW_CSS = '''
.st-key-employee-portal :is(.st-key-employee-balance-settled,.st-key-employee-balance-unpaid) {
    padding:.8rem 1rem; gap:.4rem; border:1px solid #cfdfd5; border-radius:12px; background:#f1f7f3;
}
.st-key-employee-portal [data-testid="stMetricValue"] {color:#14633e; font-weight:700;}
.st-key-employee-portal .st-key-employee-balance-unpaid {
    background:#fff0dc; border-color:#eed5b6;
}
.st-key-employee-balance-unpaid [data-testid="stMetricValue"] {color:#914200;}
.employee-closing-date {margin:0; font-size:.875rem; color:#354b40;}
.employee-closing-date strong {margin-inline-start:.4rem; font-variant-numeric:tabular-nums;}
@media (max-width:760px) {
    [data-testid="stMainBlockContainer"]:has(.st-key-employee-portal) {
        padding:3.5rem .75rem 2rem;
    }
    .st-key-employee-portal h1 {font-size:clamp(1.35rem,5.7vw,2rem); padding:.25rem 0;}
    .st-key-employee-portal [data-testid="stMetricValue"] {font-size:1.8rem;}
}
'''

EMPLOYEE_TABLE_CSS = '''
/* Spreadsheet-style cells for the read-only employee history. */
.employee-history {overflow:auto; max-height:min(60dvh,32rem); border:1px solid #cbd8d0; border-radius:4px;}
.employee-history table {width:100%; margin:0; border-collapse:separate; border-spacing:0; white-space:nowrap;}
.employee-history table :is(th,td) {font-size:1rem; padding:.6rem .75rem; text-align:right;
    border:0; border-right:1px solid #cbd8d0; border-bottom:1px solid #cbd8d0;
    font-variant-numeric:tabular-nums;}
.employee-history table th {position:sticky; top:0; z-index:2; background:#dcebe1; color:#183e2d; font-weight:700; text-align:center;}
.employee-history table td {background:#fff;}
.employee-history table tbody tr:nth-child(even) td {background:#f4f8f5;}
.employee-history table :is(th,td):first-child {position:sticky; left:0; z-index:1; text-align:center;
    border-right-color:#97b2a3; box-shadow:none; width:1%; padding-inline:.55rem;}
.employee-history table th:first-child {z-index:3;}
.employee-history table td:first-child {background:#eaf2ed; font-weight:650;}
.employee-history table tbody tr:nth-child(even) td:first-child {background:#e4efe7;}
.employee-history table :is(th,td):last-child {border-right:0;}
.employee-history table tbody tr:last-child td {border-bottom:0;}
.employee-history table .total-divider {border-right:3px solid #97b2a3;}
.employee-history table .status-cell {text-align:center;}
.employee-settlements .status {display:inline-block;padding:3px 8px;border-radius:6px;
    font-size:13px;font-weight:600;line-height:20px;}
.employee-settlements .complete {background:#d9eee1;color:#14633e;}
.employee-settlements .unpaid {background:#fff0dc;color:#914200;}
.employee-settlements .overpaid {background:#e4efff;color:#245ca4;}
@media (max-width:760px) {
    .employee-history {scrollbar-width:none; border-bottom:0;}
    .employee-history table tbody tr:last-child td {border-bottom:1px solid #cbd8d0;}
    .employee-history::-webkit-scrollbar {display:none;}
    .employee-history table :is(th,td) {padding:.55rem .45rem; font-size:.9rem;}
    .employee-history table :is(th,td):first-child {padding-inline:.4rem;}
}
'''

TOKEN_FORMAT = re.compile(r'[A-Za-z0-9_-]{43}')


def render_details_table(rows):
    columns = ('날짜', '선불', '착불', '공제금액', '합계', '입금금액', '누적 잔액', '정산 상태')
    labels = {'누적 잔액': '미입금금액', '정산 상태': '상태'}
    classes = {'합계': 'total-divider', '정산 상태': 'status-cell'}
    header = ''.join(f'<th scope="col" class="{classes.get(label, "")}">{labels.get(label, label)}</th>' for label in columns)
    body = []
    for row in reversed(rows):
        balance = row['누적 잔액']
        status, status_class = ('미입금', 'unpaid') if balance > 0 else (
            ('초과입금', 'overpaid') if balance < 0 else ('정산 일치', 'complete')
        )
        day = escape(row['날짜'][:10])
        short_day = day[2:].replace('-', '.')
        date_cell = f'<time datetime="{day}" aria-label="{day}">{short_day}</time>'
        badge = f'<span class="status {status_class}">{status}</span>'
        cells = []
        for key in columns:
            if key == '날짜':
                cell = date_cell
            elif key == '정산 상태':
                cell = badge
            else:
                value = row.get(key, 0)
                cell = f'{value:,}' if isinstance(value, (int, float)) else escape(str(value))
            cells.append(f'<td class="{classes.get(key, "")}">{cell}</td>')
        body.append('<tr>' + ''.join(cells) + '</tr>')
    st.markdown(
        f'<style>{EMPLOYEE_TABLE_CSS}</style>\n'
        f'<div class="employee-settlements"><div class="employee-history" tabindex="0" aria-label="날짜별 정산 내역">'
        f'<table aria-label="날짜별 정산 내역"><thead><tr>{header}</tr></thead>'
        f'<tbody>{"".join(body)}</tbody></table></div></div>',
        unsafe_allow_html=True,
    )


def balance_report(openings, rows, documents, em, cutoff):
    start = cutoff.replace(day=1)
    effective = adjusted_openings(openings, documents, start.isoformat())
    effective = {em: effective[em]} if em in effective else {}
    report = employee_ledger(rows, cutoff.year, cutoff.month, effective, as_of=cutoff.isoformat())
    account = next((r for r in report['summary'] if r['EM번호'] == em), {})
    return account, report['rows']


def employee_history(inputs, em, start, end):
    openings, rows, documents = inputs
    openings = {em: openings[em]} if em in openings else {}
    rows = [row for row in rows if row['EM번호'] == em]
    previous, _ = balance_report(openings, rows, documents, em, start-timedelta(days=1))
    current, _ = balance_report(openings, rows, documents, em, end)
    details = []
    month = start.replace(day=1)
    while month <= end:
        next_month = (month.replace(day=28)+timedelta(days=4)).replace(day=1)
        account, month_rows = balance_report(openings, rows, documents, em, min(end, next_month-timedelta(days=1)))
        visible = [r for r in month_rows if r['날짜'][:10] >= start.isoformat() and not r.get('_display_only')]
        if visible:
            visible[0]['전월 이월'] = account.get('전월 이월', 0)
            visible[0]['시작 잔액'] = account.get('시작 잔액', 0)
        details.extend(visible)
        month = next_month
    return previous.get('누적 잔액', 0), current.get('누적 잔액', 0), details


def unpaid_dates(details, balance):
    """Allocate payments to the oldest outstanding amounts in the visible period."""
    outstanding = deque()
    credit = 0
    running = 0

    def apply(amount, day=None):
        nonlocal credit, running
        running += amount
        if amount > 0:
            used = min(credit, amount)
            credit -= used
            if amount > used:
                outstanding.append((day, amount - used))
        elif amount < 0:
            payment = -amount
            while payment and outstanding:
                due_day, due = outstanding.popleft()
                if payment < due:
                    outstanding.appendleft((due_day, due - payment))
                    payment = 0
                else:
                    payment -= due
            credit += payment

    for row in details:
        day = date.fromisoformat(row['날짜'][:10])
        # A starting balance or a month-boundary adjustment has no visible transaction date.
        apply(row['이전 잔액'] - running)
        apply(row['합계'], day)
        apply(-row.get('입금금액', 0), day)

    if running != balance:
        return []
    return list(dict.fromkeys(day for day, _ in outstanding if day is not None))



def render_employee_view(notion, branch, token, today, *, require_password=False, link_only=False):
    if not TOKEN_FORMAT.fullmatch(token):
        st.error('사용할 수 없는 링크입니다.')
        return
    try:
        page = employee_page(notion, LINK_FIELD, token)
        if not page:
            st.error('사용할 수 없는 링크입니다.')
            return
        props = page['properties']
        em = notion.plain(props.get('EM번호', {})).strip()
        name = notion.plain(props.get('성명', {})).strip()
        if not name or not re.fullmatch(r'\d{5,12}', em):
            st.error('사용할 수 없는 링크입니다.')
            return
        credential = '' if link_only else notion.plain(props.get(PASSWORD_FIELD, {}))
        if require_password and not credential:
            st.error('비밀번호가 아직 설정되지 않았습니다. 관리자에게 문의해주세요.')
            return
        require_password = require_password or bool(credential)
        identity = (branch, em, token, name, credential if require_password else None)
        if not link_only and st.session_state.get('verified_employee_view') != identity:
            with st.form('verify_employee'):
                entered = st.text_input(
                    '직원 비밀번호' if require_password else '성명',
                    type='password' if require_password else 'default',
                    max_chars=128 if require_password else 80,
                )
                submitted = st.form_submit_button('내역 보기')
            if not submitted:
                return
            if require_password:
                valid, blocked = authenticate_password((branch, token), entered, credential)
                if not valid:
                    st.error('잠시 후 다시 시도해주세요.' if blocked else '비밀번호를 확인해주세요.')
                    return
            elif not hmac.compare_digest(entered.strip().encode(), name.encode()):
                st.error('등록된 이름을 확인해주세요.')
                return
            st.session_state['verified_employee_view'] = identity

        @st.fragment(run_every=30)
        def check_link():
            try:
                current = notion.request('GET', f'/pages/{page["id"]}')
                current_props = current.get('properties', {})
                valid = (
                    not current.get('archived') and not current.get('in_trash')
                    and current_props.get('사용여부', {}).get('checkbox')
                    and notion.plain(current_props.get(LINK_FIELD, {})) == token
                    and notion.plain(current_props.get('EM번호', {})).strip() == em
                    and notion.plain(current_props.get('성명', {})).strip() == name
                    and (not require_password or notion.plain(current_props.get(PASSWORD_FIELD, {})) == credential)
                )
            except NotionError:
                valid = False
            if not valid:
                st.session_state.pop('verified_employee_view', None)
                st.rerun(scope='app')

        check_link()
        notion.settlement, schema = notion.resolve(notion.settlement)
        notion._monthly_relation = schema.get('월별정산', {}).get('relation', {})
        inputs = load_ledger_inputs(notion, today.year, today.month)
        openings, rows, _ = inputs
        first = min((date.fromisoformat(r['날짜'][:10]) for r in rows
                     if r['EM번호'] == em and r['날짜'][:10] <= today.isoformat()), default=today)
        opening_date = openings.get(em, {}).get('날짜')
        if opening_date:
            first = min(first, date.fromisoformat(opening_date))
        closed = max((date.fromisoformat(r['날짜'][:10]) for r in rows
                      if r.get('정산마감') and r['날짜'][:10] <= today.isoformat()), default=None)
        opening = {em: openings[em]} if em in openings else {}
        own_rows = [r for r in rows if r['EM번호'] == em]
        account, _ = balance_report(opening, own_rows, inputs[2], em, today)
        balance = account.get('누적 잔액', 0)
        label = '미정산 금액' if balance >= 0 else '초과입금금액'
        balance_style = 'unpaid' if balance > 0 else 'settled'
        default_start = closed + timedelta(days=1) if closed else first
        closed_label = closed.strftime('%y.%m.%d') if closed else '마감 기록 없음'
        details = employee_history(inputs, em, default_start, today)[2] if default_start <= today else []
        pending_dates = unpaid_dates(details, balance) if balance > 0 else []
        with st.container(key='employee-portal'):
            st.html(f'<style>{EMPLOYEE_VIEW_CSS}</style>')
            st.title(f'{name}님 정산 조회')
            with st.container(key=f'employee-balance-{balance_style}'):
                st.html(f'<p class="employee-closing-date">최근 정산 마감일 '
                        f'<strong>{closed_label}</strong></p>')
                st.metric(label, f'{abs(balance):,}원')
                if pending_dates:
                    days = ', '.join(day.strftime('%m/%d') for day in pending_dates)
                    st.caption(f'({days} 미입금)')
            if default_start > today:
                st.info('최근 마감 이후 조회할 내역이 없습니다.')
                return
            if not details:
                st.info('조회할 정산 내역이 없습니다.')
                return
            render_details_table(details)
    except (NotionError, ValueError):
        st.error('정산 내역을 불러올 수 없습니다. 관리자에게 문의해주세요.')
