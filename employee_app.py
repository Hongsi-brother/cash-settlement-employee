"""Public Streamlit entry point for the employee read-only portal."""
from datetime import datetime
import os
from zoneinfo import ZoneInfo

import streamlit as st

from employee_link_admin import LINK_QUERY
from employee_portal import TOKEN_FORMAT, render_employee_view
from notion_api import NotionClient, NotionError

BRANCHES = {'화순': '', '오치': 'OCHI_'}


class ReadOnlyNotionClient(NotionClient):
    def request(self, method, path, payload=None):
        if method != 'GET' and not (
            method == 'POST' and path.startswith('/data_sources/') and path.endswith('/query')
        ):
            raise NotionError('직원 조회 앱에서는 데이터를 변경할 수 없습니다.')
        return super().request(method, path, payload)


def setting(name):
    try:
        return str(st.secrets.get(name, os.getenv(name, ''))).strip()
    except (FileNotFoundError, KeyError):
        return os.getenv(name, '').strip()


def employee_client(branch):
    prefix = BRANCHES[branch]
    token = setting('EMPLOYEE_NOTION_TOKEN')
    employee = setting(prefix + 'NOTION_EMPLOYEE_DATA_SOURCE_ID')
    settlement = setting(prefix + 'NOTION_SETTLEMENT_DATA_SOURCE_ID')
    if not token or not employee or not settlement:
        raise NotionError('직원 조회 연결이 설정되지 않았습니다.')
    client = ReadOnlyNotionClient(token, settlement, employee)
    if client.employee == client.settlement:
        raise NotionError('직원 DB와 정산 DB를 확인해주세요.')
    if branch == '오치':
        other_ids = {
            client.normalize_id(value)
            for value in (setting('NOTION_EMPLOYEE_DATA_SOURCE_ID'), setting('NOTION_SETTLEMENT_DATA_SOURCE_ID'))
            if value
        }
        if other_ids.intersection((client.employee, client.settlement)):
            raise NotionError('지점별 DB 연결을 확인해주세요.')
    return client


st.set_page_config(page_title='내 정산 조회', layout='wide')
branch, _, token = st.query_params.get(LINK_QUERY, '').partition('.')
if branch not in BRANCHES or not TOKEN_FORMAT.fullmatch(token):
    st.info('관리자에게 받은 직원 전용 링크로 접속해주세요.')
    st.stop()
try:
    client = employee_client(branch)
except NotionError:
    st.error('직원 조회를 사용할 수 없습니다. 관리자에게 문의해주세요.')
    st.stop()
require_password = setting('EMPLOYEE_REQUIRE_PASSWORD').lower() not in ('', 'false')
render_employee_view(
    client, branch, token, datetime.now(ZoneInfo('Asia/Seoul')).date(),
    require_password=require_password, link_only=not require_password,
)
