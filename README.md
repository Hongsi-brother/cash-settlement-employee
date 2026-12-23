# 직원 정산 조회

Streamlit Community Cloud에서 `main` 브랜치의 `employee_app.py`를 진입점으로 배포합니다.

Streamlit Secrets에 조회 전용 Notion Integration의 `EMPLOYEE_NOTION_TOKEN`과
`NOTION_EMPLOYEE_DATA_SOURCE_ID`, `NOTION_SETTLEMENT_DATA_SOURCE_ID`를 설정합니다.
오치의 데이터 원본에는 `OCHI_` 접두어를 붙입니다. 연결된 월별 확정 장부도 조회 권한이 필요합니다.

배포 후 관리자 앱의 `EMPLOYEE_LINK_BASE_URL`을 직원용 앱 주소로 설정합니다.
관리자 앱에서 발급한 개인 링크로 조회합니다. 직원별 비밀번호를 다시 요구하려면
직원 앱 Secrets에 `EMPLOYEE_REQUIRE_PASSWORD = "true"`를 추가합니다.
