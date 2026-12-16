"""Shared pool headings used by the table and workspace import templates."""


def pool_columns(workspace, *, email_source_column=False, outreach_status_column=False):
    """Pool headings. The pool table shows the email source as a badge in the
    Email cell; comparison tables that review source changes keep a column."""
    columns = {'Name': 'name', 'Status': 'readiness'}
    if outreach_status_column:
        columns['Outreach status'] = 'contact_status'
    columns.update({'Organisation': 'organization', 'Source': 'discovery_source_label',
                    'Country/region': 'country', 'Sector': 'sector'})
    if workspace == 'judges':
        columns.update({'Judge category': 'judge_category_label', 'Judge history': 'judge_history_label',
                        'Relevant experience': 'experience_label',
                        'Total experience': 'total_experience_label'})
    else:
        columns['Eligibility'] = 'eligibility_label'
        columns['Graduation year'] = 'graduation_label'
    columns['Email'] = 'email'
    if email_source_column:
        columns['Email source'] = 'reliability_source'
    columns['Email verification'] = 'reliability_verification'
    return columns
