from notion_api import NotionError

LINK_FIELD = '직원조회 링크'
LINK_QUERY = 'employee_view'


def employee_page(notion, field, value, *, create_schema=False):
    notion.employee, schema = notion.resolve(notion.employee)
    if LINK_FIELD not in schema:
        if not create_schema:
            return None
        notion.request('PATCH', f'/data_sources/{notion.employee}',
                       {'properties': {LINK_FIELD: {'rich_text': {}}}})
    elif schema[LINK_FIELD].get('type') != 'rich_text':
        raise NotionError('직원조회 링크 속성은 텍스트여야 합니다.')
    matches = notion.query_all(notion.employee, {
        'property': field, 'rich_text': {'equals': value},
    })
    if len(matches) != 1:
        return None
    page = matches[0]
    return page if page['properties'].get('사용여부', {}).get('checkbox') else None
