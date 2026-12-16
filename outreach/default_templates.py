"""Starter invitation text for a fresh installation."""

DOCUMENT_INVITATIONS = {
    audience: {
        "subject": subject,
        "body": "Dear {first_name},\n\n" + invitation + "\n\nKind regards,\nThe organising team",
        "links": [],
    }
    for audience, subject, invitation in (
        ("Founder", "Startup competition invitation", "We would like to invite your team to apply to our startup competition."),
        ("Judge", "Invitation to judge a startup competition", "We would like to invite you to join our judging panel."),
        ("Returning judge", "Invitation to return as a judge", "We would like to invite you to return to our judging panel."),
    )
}
