"""Recognise explicit decisions in the new portion of an invitation reply."""
from dataclasses import dataclass
from datetime import datetime, timezone
import re


@dataclass(frozen=True)
class Decision:
    outcome: str
    evidence: str


_QUOTED = re.compile(
    r"^(?:>|[-_]{3,}|(?:from|sent|to|subject):\s|on\b.{1,400}\bwrote:\s*$|"
    r"begin forwarded message\b|original message\b|sent from my\b|sent from outlook\b|"
    r"get outlook for\b|(?:best|kind) regards\b|regards[,! ]|best[,!]|sincerely\b)", re.I)
_OUTLOOK_HEADER = re.compile(
    r"^[ \t]*From:[ \t]*(?P<sender>[^\n]+)\n(?:[ \t]*\n)*[ \t]*Sent:[ \t]*(?P<sent>[^\n]+)\n"
    r"(?:[ \t]*\n)*[ \t]*To:[ \t]*(?P<recipient>[^\n]+)\n"
    r"(?:[ \t]*\n)*(?:[ \t]*Cc:[^\n]*\n(?:[ \t]*\n)*)?[ \t]*Subject:[ \t]*(?P<subject>[^\n]+)\n",
    re.I | re.M)
_ADDRESS = re.compile(r"(?<![\w.+%-])[a-z0-9.!#$%&'*+/=?^_{}|~-]+@[a-z0-9.-]+\.[a-z]{2,}(?![\w.-])", re.I)
_LEADING_BLANKS = re.compile(r'\s+')
_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'"})
_INLINE_QUOTE = re.compile(r'“[^”]*”|‘[^’]*’|"[^"]*"|(?<!\w)\x27[^\x27\n]{10,}\x27(?!\w)|`[^`]*`')
_REPORTED = re.compile(r"\b(?:said|says|saying|thought|think|say|quoted|wrote|reply with|"
                       r"wonder(?:ing)?|want(?:ed)? (?:me|us) to|assum(?:e|ed)|never|he|she|they)\b", re.I)

_PARTICIPATE = (r"(?:participate|attend|take part|join (?:again|the|this|you|as|your)|"
                r"serve as (?:a |an |your )?judge|be (?:a |an |your )?judge|"
                r"(?:be |serve )on (?:the|your) (?:judging )?panel|judge (?:the|this|for))\b")
_DECLINE_INVITATION = (r"decline\b(?=\s*(?:[.!?,]|$|(?:due to|because|"
                       r"(?:your|the|this) (?:invitation|offer|role))\b))")
_ACCEPT_INVITATION = r"accept\s+(?:your|the|this)\s+(?:invitation|offer|role)\b"
_CONFIRM_PARTICIPATION = (r"confirm\s+(?:(?:my|our)\s+(?:participation|attendance|acceptance)\b|"
                          r"(?:that\s+)?(?:i|we)\s+(?:will|can)\s+" + _PARTICIPATE + r")")
_ACCEPT = re.compile(
    r"\b(?:i|we)\s+(?:(?:formally |gladly |happily |would like to )?" + _ACCEPT_INVITATION + r"|"
    r"have\s+accepted\s+(?:your|the|this)\s+(?:invitation|offer|role)\b|"
    r"(?:can\s+)?" + _CONFIRM_PARTICIPATION + r"|"
    r"will\s+" + _PARTICIPATE + r")|"
    r"\b(?:i'll|we'll)\s+" + _PARTICIPATE + r"|"
    r"\b(?:i'd|we'd|i would|we would|i am|we are|i'm|we're)\s+(?:be\s+)?"
    r"(?:very\s+)?(?:happy|delighted|pleased|honou?red|glad)\s+to\s+(?:(?:continue to )?" + _PARTICIPATE +
    r"|" + _ACCEPT_INVITATION + r"|" + _CONFIRM_PARTICIPATION + r")|"
    r"\b(?:happy|delighted|pleased|glad)\s+to\s+" + _PARTICIPATE + r"|"
    r"\b(?:would|will)\s+be\s+(?:happy|delighted|pleased|honou?red|glad|an honou?r)\s+to\s+"
    r"(?:" + _PARTICIPATE + r"|accept\b(?!\s+(?!your\b|the\b|this\b|and\b)\w))|"
    r"\b(?:would|will)\s+be\s+an honou?r\s+to\s+(?:be\s+)?join as (?:a |the )?(?:judge|judging panel)\b|"
    r"\byes[,!]\s+(?:very\s+)?happy to (?:continue to help|help again)\b|"
    r"\bsure[,.!]\s+(?:i\s+)?(?:would|will)\s+be happy to(?=[.!]|$)|"
    r"\bplease\s+include\s+(?:me|us)\s+(?:in|on)\s+the\s+(?:international\s+)?judging\s+panel\b|"
    r"\b(?:i|we)\s+would\s+with\s+great\s+pleasure\s+" + _PARTICIPATE + r"|"
    r"\b(?:please\s+)?count\s+(?:me|us)\s+in\b", re.I)
_DECLINE = re.compile(
    r"\b(?:i|we)\s+(?:(?:must|have to|will have to|need to)\s+(?:regretfully |respectfully )?" + _DECLINE_INVITATION + r"|"
    r"(?:respectfully |regretfully )?decline\s+(?:your|the|this)\s+(?:invitation|offer|role)\b|"
    r"(?:cannot|can't|will not be able to|won't be able to|am unable to|are unable to)\s+" +
    r"(?:" + _PARTICIPATE + r"|make it\b))|"
    r"\b(?:i'm|we're)\s+(?:(?:afraid|sorry)\s+(?:that\s+)?(?:i|we)\s+(?:cannot|can't|won't be able to)\s+"
    r"|unable\s+to\s+)" + _PARTICIPATE + r"|"
    r"\b(?:i'll|we'll)\s+have to\s+" + _DECLINE_INVITATION, re.I)
_CONDITIONAL = re.compile(
    r"\b(?:if|unless|provided that|on condition that|subject to|depending on|"
    r"tentative(?:ly)?|might|perhaps|possibly|maybe|pending|not yet sure|"
    r"can't confirm|cannot confirm|still (?:checking|waiting|deciding)|"
    r"out of (?:the )?office|automatic reply|do not accept|don't accept)\b", re.I)
_AFTER = re.compile(r"\b(?:but|however|except|unless|unfortunately|cannot|can't|won't|"
                    r"not (?:sure|available|able|possible))\b", re.I)
_SCOPE = re.compile(r"\b(?:in person|online|briefing|rehearsal|training|meeting|call|"
                    r"(?:this|that) (?:day|week|time slot)|instead|only)\b", re.I)
_COURTESY = re.compile(r"^(?:please\s+)?(?:let (?:me|us) know|contact (?:me|us)|feel free to reach out)\s+if\b", re.I)


def windows_rules():
    """Share the conservative local classifier's patterns with paired Windows helpers."""
    return {'version': 1, **{name: rule.pattern for name, rule in {
        'quoted': _QUOTED, 'inline_quote': _INLINE_QUOTE, 'reported': _REPORTED, 'accept': _ACCEPT,
        'decline': _DECLINE, 'conditional': _CONDITIONAL, 'after': _AFTER, 'scope': _SCOPE,
        'courtesy': _COURTESY,
    }.items()}}


def quoted_reply(body, candidate_email, organiser_email, *, quoted_timezone=None):
    """Read the direct candidate quotation in a verified Outlook follow-up."""
    text = body.replace('\r\n', '\n').replace('\r', '\n').replace('\ufeff', '')
    header = _OUTLOOK_HEADER.search(text)
    # The first From line must be this complete header, never an older quoted turn.
    first_from = re.search(r'^[ \t]*From:', text, re.I | re.M)
    if (not header or header.start() != first_from.start()
            or {value.casefold() for value in _ADDRESS.findall(header['sender'])} != {candidate_email.casefold()}
            or organiser_email.casefold() not in {value.casefold() for value in _ADDRESS.findall(header['recipient'])}):
        return None
    date = header['sent'].strip()
    for date_format in ('%A, %d %B %Y %I:%M %p', '%A, %B %d, %Y %I:%M %p',
                        '%A, %d %B %Y %H:%M:%S', '%A, %d %B %Y %H:%M'):
        try:
            sent = datetime.strptime(date, date_format)
            if quoted_timezone is not None:
                sent = sent.replace(tzinfo=quoted_timezone)
            return sent.astimezone(timezone.utc), header['subject'].strip(), text[header.end():].lstrip()
        except ValueError:
            continue
    return None


def authored_reply(body):
    """Take the new reply above quoted correspondence and signatures."""
    authored = []
    for line in body.splitlines():
        line = line.strip()
        if _QUOTED.search(line) or line == '--':
            break
        authored.append(line)
    return '\n'.join(authored).strip()


def infer_decision(body):
    """Return a decision only when the candidate's own wording is unambiguous."""
    text = _LEADING_BLANKS.sub(' ', authored_reply(body)).strip()
    # Replace inline quotations with spaces so evidence can use original offsets.
    normal = _INLINE_QUOTE.sub(lambda match: ' ' * len(match.group()), text).translate(_APOSTROPHES)
    if not normal:
        return None
    acceptance = _ACCEPT.search(normal)
    refusal = _DECLINE.search(normal)
    if bool(acceptance) == bool(refusal):
        return None
    match = acceptance or refusal
    end = re.search(r'[.!?]', normal[match.end():])
    end_position = match.end() + end.end() if end else len(normal)
    start = max(normal.rfind(delimiter, 0, match.start()) for delimiter in '.!?') + 1
    remaining = ' '.join(sentence.strip() for sentence in re.split(r'[.!?]+', normal[end_position:])
                         if not _COURTESY.match(sentence.strip()))
    decision_sentence = normal[start:end_position]
    suffix = normal[match.end():end_position] + ' ' + remaining
    if ((end and end.group() == '?') or _REPORTED.search(normal[start:match.start()])
            or _CONDITIONAL.search(normal[:end_position] + ' ' + remaining)
            or _SCOPE.search(decision_sentence)
            or (acceptance and _AFTER.search(suffix))
            or (refusal and re.search(r'\b(?:but|however|instead)\b', suffix, re.I))):
        return None
    evidence = text[start:end_position].strip()
    if len(evidence) > 450:
        evidence = text[match.start():match.end()]
    return Decision('Accepted' if acceptance else 'Declined', evidence)
