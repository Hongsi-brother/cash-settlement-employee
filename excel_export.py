"""Build in-memory settlement workbooks for the current saved view."""
from io import BytesIO
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

SUMMARY_COLUMNS = ['성명','EM번호','전월 이월','시작 잔액','선불','착불','공제건수','공제금액','합계','입금금액','누적 잔액','미입금금액','초과입금금액','정산 상태']
DETAIL_COLUMNS = ['성명','선불','착불','공제건수','공제금액','합계','입금금액','이전 잔액','당일 차액','누적 잔액','정산 상태','특이사항']
LABELS = {'성명':'EM','입금금액':'입금금액 (수기)','이전 잔액':'이전 누적잔액'}


def workbook_bytes(sheets, summary=False, employee=False):
    workbook = Workbook()
    workbook.remove(workbook.active)
    columns = SUMMARY_COLUMNS if summary else DETAIL_COLUMNS
    if employee:
        columns = ['날짜', *DETAIL_COLUMNS]
    for name, rows in sheets.items():
        sheet = workbook.create_sheet(name)
        fields = list(columns)
        if not summary and any('환상평가' in row for row in rows):
            fields.insert(-1, '환상평가')
        sheet.append([field if summary or employee else LABELS.get(field, field) for field in fields])
        for row in rows:
            values = [row.get(field, '' if field in ('성명','EM번호','정산 상태','특이사항') else 0) for field in fields]
            sheet.append(values)
            for cell in sheet[sheet.max_row]:
                if isinstance(cell.value, str):
                    # Force literal text, including names/memos beginning with "=".
                    cell.data_type = 's'
                elif isinstance(cell.value, (int, float)):
                    cell.number_format = '#,##0'
                cell.alignment = Alignment(vertical='center', wrap_text=True)
        for cell in sheet[1]:
            cell.font = Font(bold=True, color='FFFFFF')
            cell.fill = PatternFill('solid', fgColor='243E35')
        for index, field in enumerate(fields, 1):
            sheet.column_dimensions[get_column_letter(index)].width = 32 if field == '특이사항' else 18
        sheet.freeze_panes = 'B2'
        sheet.auto_filter.ref = sheet.dimensions
    if not sheets:
        workbook.create_sheet('내역 없음')
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
