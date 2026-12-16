"""Generate the blank import and outreach templates from source."""

from pathlib import Path
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook
from openpyxl.styles import Font

ASSETS = Path(__file__).resolve().parent / 'assets'
CONTACT = ['First name', 'Last name', 'Organisation', 'Email', 'Country/region']
EVIDENCE = ['Email source', 'Email verification', 'Sector', 'Role / title', 'LinkedIn URL', 'Organisation website']
SOURCE = ['Source', 'Source URL']
FOCUS = ['primary_focus_area', 'secondary_focus_area']
TEMPLATES = {
    'founders-candidate-template.xlsx': ('Candidates', CONTACT + ['Student status', 'Graduation year'] + EVIDENCE + SOURCE),
    'judges-candidate-template.xlsx': ('Candidates', CONTACT + ['Judge history'] + EVIDENCE +
        ['Judge category', 'Relevant experience (years)', 'Total experience (years)'] + SOURCE),
    'seed-source-template.xlsx': ('Seed Sources', SOURCE + ['Organisation', 'Country/region', 'Source type', 'Judge type']),
    'matching-startups-template.xlsx': ('Startups', ['startup_id', 'startup_name', *FOCUS, 'revenue_group']),
    'matching-judges-template.xlsx': ('Judges', ['judge_id', 'judge_name', *FOCUS, 'primary_experience_role',
        'secondary_experience_role', 'min_assignments', 'max_assignments']),
}


def build_word_template():
    paragraphs = [
        'Subject: Invitation to a startup competition',
        'Dear {first_name},',
        'We would like to invite you to participate in our startup competition.',
        'Kind regards,',
        'The organising team',
    ]
    body = ''.join(f'<w:p><w:r><w:t>{escape(value)}</w:t></w:r></w:p>' for value in paragraphs)
    with ZipFile(ASSETS / 'outreach-template.docx', 'w', ZIP_DEFLATED) as doc:
        doc.writestr('[Content_Types].xml',
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        doc.writestr('_rels/.rels',
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="word/document.xml" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"/></Relationships>')
        doc.writestr('word/document.xml',
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f'<w:body>{body}<w:sectPr/></w:body></w:document>')


def main():
    for filename, (sheet_name, headers) in TEMPLATES.items():
        book = Workbook()
        sheet = book.active
        sheet.title = sheet_name
        sheet.append(headers)
        sheet.freeze_panes = 'A2'
        for cell in sheet[1]:
            cell.font = Font(bold=True)
            sheet.column_dimensions[cell.column_letter].width = max(18, min(len(cell.value) + 4, 40))
        book.save(ASSETS / filename)
    build_word_template()


if __name__ == '__main__':
    main()
