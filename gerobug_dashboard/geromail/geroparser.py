import email
import imaplib
import time
import re
import hashlib
import logging
import os
import secrets
import ssl
import traceback
from email.utils import parsedate_tz, mktime_tz, parseaddr
from email.header import decode_header
from datetime import datetime, timedelta
from unicodedata import normalize
from django.db import connection, transaction
from django.utils import timezone

import gerocert.gerocert
from . import gerocard
from . import gerosecure
from . import gerofilter
from . import geromailer
from . import geronotify
from dashboards.models import (APPEAL_WINDOW_DAYS, BOUNTY_CALC_STATUS,
                               PROCESSED_MAIL_RETENTION_DAYS, BugHunter, BugReport,
                               BugReportUpdate, BugReportAppeal, BugReportNDA,
                               BugReportHunterComment, ProcessedMail)
from prerequisites.models import MailBox
from gerobug.settings import MEDIA_ROOT


# IMAP CONFIG
EMAIL           = ""
PWD             = ""
IMAP_SERVER     = ""
IMAP_PORT       = 0
MAX_RENEWALS    = 3

MAILBOX_READY   = False
PARSER_RUNNING  = False
ERROR_COUNT     = 0


def _get_ssl_context():
    ctx = ssl.create_default_context()
    return ctx


def read_submission(msg):
    body = rm_html_tags(extract_email_body(msg)).strip()
    pdf, reason, size = gerofilter.extract_pdf_sized(msg)
    return body, pdf, gerofilter.pdf_reason_text(reason, size)


MAX_RAW_MESSAGE_BYTES = 40 * 1024 * 1024
MAX_HEADER_BYTES = 65537
MAX_MIME_DEPTH = 8
MAX_TEXT_PART_BYTES = 2097152

PREFLIGHT_ITEMS = '(RFC822.SIZE BODYSTRUCTURE BODY.PEEK[HEADER]<0.65537>)'

_IMAP_SPACE = b" \t\r\n"
_IMAP_ATOM_STOP = b' \t\r\n()"{'


def _imap_response_parts(rows):
    text = []
    literals = []
    for row in rows or []:
        if isinstance(row, tuple):
            if isinstance(row[0], (bytes, bytearray)):
                text.append(bytes(row[0]))
            literals.append(bytes(row[1]) if isinstance(row[1], (bytes, bytearray)) else b"")
        elif isinstance(row, (bytes, bytearray)):
            text.append(bytes(row))
    return b"".join(text), literals


def _imap_tokens(data, literals):
    tokens = []
    pos = 0
    end = len(data)
    used = 0
    while pos < end:
        ch = data[pos:pos + 1]
        if ch in _IMAP_SPACE:
            pos += 1
        elif ch in b"()":
            tokens.append(ch.decode("ascii"))
            pos += 1
        elif ch == b'"':
            pos += 1
            chunk = []
            closed = False
            while pos < end:
                c = data[pos:pos + 1]
                if c == b"\\" and pos + 1 < end:
                    chunk.append(data[pos + 1:pos + 2])
                    pos += 2
                    continue
                if c == b'"':
                    pos += 1
                    closed = True
                    break
                chunk.append(c)
                pos += 1
            if not closed:
                raise ValueError("unterminated quoted string")
            tokens.append(("s", b"".join(chunk)))
        elif ch == b"{":
            close = data.find(b"}", pos)
            if close == -1:
                raise ValueError("unterminated literal length")
            digits = data[pos + 1:close]
            if not digits or not digits.isdigit():
                raise ValueError("literal length is not a number")
            tokens.append(("s", literals[used] if used < len(literals) else b""))
            used += 1
            pos = close + 1
            if data[pos:pos + 2] == b"\r\n":
                pos += 2
            elif data[pos:pos + 1] == b"\n":
                pos += 1
        else:
            stop = pos
            while stop < end and data[stop:stop + 1] not in _IMAP_ATOM_STOP:
                stop += 1
            tokens.append(("a", data[pos:stop]))
            pos = stop
    return tokens


def _imap_list(tokens, start):
    if start >= len(tokens) or tokens[start] != "(":
        raise ValueError("expected a parenthesised list")
    top = []
    stack = [top]
    index = start + 1
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token == "(":
            node = []
            stack[-1].append(node)
            stack.append(node)
        elif token == ")":
            stack.pop()
            if not stack:
                return top, index
        else:
            stack[-1].append(token)
    raise ValueError("unbalanced parentheses")


def _imap_string(item):
    if not isinstance(item, tuple):
        return None
    if item[0] == "s":
        return item[1]
    return None if item[1].upper() == b"NIL" else item[1]


def _imap_number(item):
    if isinstance(item, tuple) and item[0] == "a" and item[1].isdigit():
        return int(item[1])
    return None


def bodystructure_shape(node):
    leaves = 0
    depth = 0
    largest_text = 0
    stack = [(node, 1)]
    while stack:
        current, level = stack.pop()
        if not isinstance(current, list) or not current:
            raise ValueError("body part is not a list")
        if level > depth:
            depth = level
        if isinstance(current[0], list):
            for child in current:
                if not isinstance(child, list):
                    break
                stack.append((child, level + 1))
            continue
        leaves += 1
        media_type = _imap_string(current[0])
        if media_type is None:
            raise ValueError("body part has no media type")
        media_type = media_type.upper()
        if media_type == b"TEXT":
            size = _imap_number(current[6]) if len(current) > 6 else None
            if size is not None and size > largest_text:
                largest_text = size
        elif media_type == b"MESSAGE" and len(current) > 8 and isinstance(current[8], list):
            stack.append((current[8], level + 1))
    return leaves, depth, largest_text


def preflight_refusal(rows):
    data, literals = _imap_response_parts(rows)
    tokens = _imap_tokens(data, literals)

    size = None
    for index, token in enumerate(tokens):
        if (isinstance(token, tuple) and token[0] == "a"
                and token[1].upper() == b"RFC822.SIZE" and index + 1 < len(tokens)):
            size = _imap_number(tokens[index + 1])
    if size is None or not 0 < size <= MAX_RAW_MESSAGE_BYTES:
        return f"the server reports its size as {size} bytes"

    shape = None
    header_bytes = None
    for index, token in enumerate(tokens):
        if not isinstance(token, tuple) or token[0] != "a":
            continue
        name = token[1].upper()
        if name == b"BODYSTRUCTURE":
            shape = bodystructure_shape(_imap_list(tokens, index + 1)[0])
        elif name.startswith(b"BODY[HEADER]") and index + 1 < len(tokens):
            value = _imap_string(tokens[index + 1])
            if value is not None:
                header_bytes = len(value)
    if shape is None or header_bytes is None:
        raise ValueError("the reply carries no BODYSTRUCTURE or no header")

    if header_bytes >= MAX_HEADER_BYTES:
        return f"its header is over {MAX_HEADER_BYTES - 1} bytes"
    leaves, depth, largest_text = shape
    if leaves > gerofilter.MAX_MIME_PARTS:
        return f"it has {leaves} MIME parts, over the {gerofilter.MAX_MIME_PARTS} we parse"
    if depth > MAX_MIME_DEPTH:
        return f"its MIME nesting is {depth} levels deep, over {MAX_MIME_DEPTH}"
    if largest_text > MAX_TEXT_PART_BYTES:
        return f"it has a text part of {largest_text} bytes, over {MAX_TEXT_PART_BYTES}"
    return ""


def bounded_fetch(mail, message_id, parts='(RFC822)'):
    number = str(int(message_id))
    status, rows = mail.fetch(number, PREFLIGHT_ITEMS)
    if status != 'OK':
        logging.getLogger("Gerologger").warning(
            f"Preflight for email ID {number} returned {status}, skipping the mail")
        return ('NO', [])
    try:
        refusal = preflight_refusal(rows)
    except (ValueError, IndexError, TypeError) as e:
        logging.getLogger("Gerologger").warning(
            f"Could not read the BODYSTRUCTURE preflight for email ID {number} "
            f"({e}); parsing the message as before")
        refusal = ""
    if refusal:
        logging.getLogger("Gerologger").warning(
            f"Email ID {number} refused before parsing: {refusal}")
        return ('NO', [])
    return mail.fetch(number, parts)


def parse_raw_message(raw):
    if len(raw) > MAX_RAW_MESSAGE_BYTES:
        raise ValueError("Message exceeds the 40 MiB limit")
    count = 0
    def factory(*args, **kwargs):
        nonlocal count
        count += 1
        if count > gerofilter.MAX_MIME_PARTS:
            raise ValueError("Message exceeds the 32 MIME part limit")
        return email.message.Message(*args, **kwargs)
    if isinstance(raw, bytes):
        return email.message_from_bytes(raw, _class=factory)
    return email.message_from_string(str(raw), _class=factory)


# SERVER RECEIVE TIME (IMAP INTERNALDATE), NEVER THE SENDER-WRITTEN Date:
# HEADER, WHICH A HUNTER CAN BACKDATE TO WIN DUPLICATE PRECEDENCE OR DODGE
# THE RATE LIMITER. fetch_response IS imaplib's (typ, data) PAIR.
def received_timestamp(fetch_response):
    now = int(time.time())
    for item in fetch_response[1] or []:
        envelope = item[0] if isinstance(item, tuple) else item
        if isinstance(envelope, bytes) and b"INTERNALDATE" in envelope:
            parsed = imaplib.Internaldate2tuple(envelope)
            if parsed is not None:
                return min(int(time.mktime(parsed)), now)
    return now


def message_timestamp(msg):
    parsed = parsedate_tz(msg.get('date') or '')
    if parsed is None:
        return int(time.time())
    try:
        return int(mktime_tz(parsed))
    except (OverflowError, ValueError, TypeError):
        return int(time.time())

def loop_sender_reason(hunter_email, our_email, auto_submitted=None):
    """Why auto-replying to this sender risks a mail loop, or "" if it is safe.

    Two Gerobug instances sharing a domain traded "Invalid Report Format"
    replies every poll cycle until one side stopped; any vacation or ticketing
    auto-responder can start the same ping-pong.

    Guards, cheapest first: our own address; a sender that declares itself
    automated (RFC 3834); then anything else on our own domain -- skipped when
    the mailbox is on a freemail provider, where "our domain" would be
    gmail.com and the guard would drop nearly every real hunter.
    """
    sender = (hunter_email or "").strip().lower()
    ours = (our_email or "").strip().lower()

    if sender and sender == ours:
        return "Self Email"

    auto = (auto_submitted or "no").strip().lower()
    if auto and not auto.startswith("no"):
        return f"Automated sender (Auto-Submitted: {auto})"

    our_domain = ours.split("@")[-1] if "@" in ours else ""
    if (our_domain and our_domain not in geromailer.FREEMAIL
            and sender.endswith("@" + our_domain)):
        return "Own-domain sender (loop guard)"

    return ""


_NUMERIC_ID_RE = re.compile(r"^[0-9]+([eE][0-9]+)?$")


def _mint_id():
    while True:
        candidate = secrets.token_hex(6).upper()
        if not _NUMERIC_ID_RE.match(candidate):
            return candidate


# GENERATE REPORT ID
def generate_id():
    for _ in range(10):
        id = _mint_id()
        if not BugReport.objects.filter(report_id=id).exists():
            return id
    return _mint_id()


_FINGERPRINT_WS = re.compile(r"\s+")


def mail_fingerprint(msg):
    _, sender = parse_sender(msg.get('from'))
    sender = str(sender or '').strip().lower()

    message_id = _FINGERPRINT_WS.sub('', str(msg.get('Message-ID') or ''))
    if message_id:
        seed = sender + "\n" + message_id.lower()
        return "mid:" + hashlib.sha256(seed.encode('utf-8', 'replace')).hexdigest()

    parts = [
        sender,
        str(msg.get('from') or ''),
        str(msg.get('date') or ''),
        str(msg.get('subject') or ''),
    ]
    try:
        body = msg.as_bytes()[:4096]
    except Exception:
        body = repr(msg.get_payload())[:4096].encode('utf-8', 'replace')
    digest = hashlib.sha256('|'.join(parts).encode('utf-8', 'replace') + b'|' + body)
    return "sha256:" + digest.hexdigest()


def claim_mail(msg):
    try:
        fingerprint = mail_fingerprint(msg)
    except Exception as e:
        logging.getLogger("Gerologger").warning(f"Could not fingerprint mail: {e}")
        return False, ''
    if not fingerprint:
        return False, ''
    try:
        _, created = ProcessedMail.objects.get_or_create(fingerprint=fingerprint)
    except Exception as e:
        logging.getLogger("Gerologger").warning(f"Ingest dedupe unavailable: {e}")
        return False, ''
    if not created:
        return True, ''
    return False, fingerprint


def release_fingerprint(fingerprint):
    if not fingerprint:
        return False
    try:
        deleted, _ = ProcessedMail.objects.filter(fingerprint=fingerprint).delete()
    except Exception as e:
        logging.getLogger("Gerologger").exception(
            f"Could not release ingest fingerprint {fingerprint}: {e}")
        return False
    return bool(deleted)


def sweep_processed_mail():
    cutoff = timezone.now() - timedelta(days=PROCESSED_MAIL_RETENTION_DAYS)
    deleted, _ = ProcessedMail.objects.filter(received_at__lt=cutoff).delete()
    if deleted:
        logging.getLogger("Gerologger").info(
            f"Pruned {deleted} ProcessedMail rows older than "
            f"{PROCESSED_MAIL_RETENTION_DAYS} days")
    return deleted


def _connect(mailbox):
    server = normalize('NFKC', str(mailbox.mailbox_imap))
    port = mailbox.mailbox_imap_port or 993
    return imaplib.IMAP4_SSL(server, port, ssl_context=_get_ssl_context(), timeout=30)


def _sanitize_imap_string(value):
    if not value:
        return ''
    return str(value).replace('"', '').replace('\\', '').replace('\r', '').replace('\n', '')


_CONFUSABLES = str.maketrans({
    "\u0430": "a", "\u0435": "e", "\u043e": "o", "\u0440": "p", "\u0441": "c", "\u0445": "x",
    "\u0443": "y", "\u0456": "i", "\u0458": "j", "\u0455": "s", "\u0501": "d", "\u04cf": "l",
    "\u03bf": "o", "\u03b1": "a", "\u03b5": "e", "\u03b9": "i", "\u03ba": "k", "\u03bd": "v",
    "\u03c1": "p", "\u03c4": "t", "\u03c5": "u", "\u03c7": "x", "0": "o", "1": "l", "3": "e",
    "5": "s", "_": "", "-": "", ".": "", " ": "",
})


def _name_skeleton(name):
    return normalize("NFKC", name or "").casefold().translate(_CONFUSABLES)


def _reserved_skeletons():
    from dashboards.validators import RESERVED_USERNAMES
    return {_name_skeleton(r) for r in RESERVED_USERNAMES}


def _brand_skeletons():
    from dashboards.models import Personalization
    brands = {"gerobug", "geromin"}
    company = Personalization.objects.filter(personalize_id=1).values_list("company_name", flat=True).first()
    if company and len(_name_skeleton(company)) >= 4:
        brands.add(_name_skeleton(company))
    return brands


def _name_words(name):
    words = set()
    current = ""
    for character in normalize("NFKC", name or ""):
        if character.isalnum():
            current += character
            continue
        if current:
            words.add(current)
            current = ""
    if current:
        words.add(current)
    skeletons = set()
    for word in words:
        skeleton = _name_skeleton(word)
        if skeleton:
            skeletons.add(skeleton)
            skeletons.add(skeleton.replace('l', 'i'))
    return skeletons


def _reserved_hit(skeleton, reserved, words=frozenset()):
    candidates = {skeleton, skeleton.replace('l', 'i')}
    for word in reserved:
        if len(word) >= 6:
            if any(word in candidate for candidate in candidates):
                return True
        elif len(word) >= 4:
            if word in words:
                return True
        elif word in candidates:
            return True
    return False


def public_hunter_name(email, name):
    name = (name or "").strip()[:30]
    skeleton = _name_skeleton(name)
    reserved = _reserved_skeletons()
    if len(skeleton) < 3 or _reserved_hit(skeleton, reserved, _name_words(name)) or any(b in skeleton for b in _brand_skeletons()):
        name = "hunter-" + hashlib.sha256(email.lower().encode()).hexdigest()[:6]
        skeleton = _name_skeleton(name)
    taken = any(_name_skeleton(n) == skeleton for n in
                BugHunter.objects.exclude(hunter_email__iexact=email).values_list("hunter_username", flat=True))
    if taken:
        name = f"{name[:23]}-{hashlib.sha256(email.lower().encode()).hexdigest()[:6]}"
    return name


# INSERT USER TO BUGHUNTER MODEL
def saveuser(email, name, score):
    if BugHunter.objects.filter(hunter_email__iexact=email).exists():
        logging.getLogger("Gerologger").warning("User already exists.")
        pass
    else:
        name = public_hunter_name(email, name)

        newuser = BugHunter()
        newuser.hunter_email = email
        newuser.hunter_username = name
        newuser.hunter_scores = score

        newuser.save()
        logging.getLogger("Gerologger").info("New User registered.")


# INSERT NEW REPORT TO BUGREPORT MODEL
def savereport(id, email, date, title, atk_type, endpoint, summary):
    newreport = BugReport()
    
    newreport.report_id = id
    newreport.hunter_email = email
    newreport.report_datetime = date
    newreport.report_title = title
    newreport.report_attack = atk_type
    newreport.report_endpoint = endpoint
    newreport.report_summary = summary
    newreport.report_status = 1

    newreport.save()


# INSERT NEW UAN TO DATABASE
def save_uan(type, id, report_id, date, summary, file):
    if type == 'U':
        newupdate = BugReportUpdate()
        
        newupdate.update_id = id
        newupdate.report_id = report_id
        newupdate.update_datetime = date
        newupdate.update_summary = summary
        newupdate.update_file = file

        newupdate.save()
    
    elif type == 'A':
        newappeal = BugReportAppeal()
        
        newappeal.appeal_id = id
        newappeal.report_id = report_id
        newappeal.appeal_datetime = date
        newappeal.appeal_summary = summary
        newappeal.appeal_file = file

        newappeal.save()
    
    elif type == 'N':
        newNDA = BugReportNDA()
        
        newNDA.nda_id = id
        newNDA.report_id = report_id
        newNDA.nda_datetime = date
        newNDA.nda_summary = summary
        newNDA.nda_file = file

        newNDA.save()


def save_comment(comment_id, report_id, date, summary):
    comment = BugReportHunterComment()

    comment.comment_id = comment_id
    comment.report_id = report_id
    comment.comment_datetime = date
    comment.comment_summary = summary

    comment.save()


# FOLDING (CRLF + WHITESPACE), BARE CR/LF, TABS AND OTHER CONTROL CHARACTERS,
# INCLUDING ONES AN ENCODED WORD DECODES TO (=?UTF-8?Q?a=0Ab?=).
_HEADER_WS = re.compile(r'[\s\x00-\x1f\x7f]+')


def mail_header_decode(text):
    if not text:
        return ""
    text = str(text)
    try:
        text = u"".join([
            part.decode(encoding or 'utf-8', errors='replace') if isinstance(part, bytes) else part
            for part, encoding in decode_header(text)])
    except Exception:
        pass
    return _HEADER_WS.sub(' ', text).strip()


SENDER_ADDRESS = re.compile(r"(?<![\w.+-])[\w.+-]++@[\w.+-]+\.\w+")
RETURN_PATH_ADDRESS = re.compile(r"(?<![a-z0-9.+_-])[a-z0-9.+_-]++@[a-z0-9.+_-]+\.[a-z]+", re.IGNORECASE)


def parse_sender(raw_from):
    raw_from = str(raw_from or "")
    display_name, addr = parseaddr(raw_from)
    match = SENDER_ADDRESS.search(addr or raw_from)
    email_address = match.group() if match else ""

    name = mail_header_decode(display_name)
    if len(name) < 3:
        name = email_address[:email_address.find('@')]

    return re.sub(r'[^\w\s\-]', '', name, flags=re.UNICODE).strip(), email_address


_RETURN_PATH_MAX = 512   # RFC 5321 CAPS A REVERSE-PATH AT 256 OCTETS


# THE ENVELOPE ADDRESS, OR None. THE MATCH MUST BE THE TAIL OF THE PARSED PATH, SO
# A QUOTED LOCAL PART (<"victim@example.com"@attacker.example>) CANNOT STAND IN FOR
# THE REAL ENVELOPE DOMAIN, WHILE A BATV TAG (prvs=1234abcd=hunter@example.com) PASSES.
def return_path_address(value):
    value = str(value or '')
    if len(value) > _RETURN_PATH_MAX:
        return None
    _, path = parseaddr(value)
    found = RETURN_PATH_ADDRESS.search(path)
    if found is None or found.end() != len(path):
        return None
    return found.group()


def sender_auth_failure(msg, hunter_email):
    auth_results = msg.get('Authentication-Results', '')
    if auth_results:
        spf_pass = bool(re.search(r'\bspf=pass\b', auth_results, re.IGNORECASE))
        dkim_pass = bool(re.search(r'\bdkim=pass\b', auth_results, re.IGNORECASE))
        if not (spf_pass or dkim_pass):
            return f'Spoofing blocked (SPF/DKIM failed): spf={spf_pass}, dkim={dkim_pass}, from={hunter_email}'

    found = return_path_address(msg.get('return-path'))
    if found is None:
        return 'Possible Spoofing Attempt (no Return-Path), Ignoring Mail!'
    if hunter_email.lower() != found.lower():
        return f'Possible Spoofing Attempt (Return-Path mismatch), Ignoring Mail! from={hunter_email}'
    return None


_NO_REPLY_LOCAL = re.compile(r"(?:^|[._+-])(?:no|do[._-]?not|dont)[._-]?reply(?:$|[._+-])", re.IGNORECASE)


def is_no_reply(address):
    address = str(address or "")
    if len(address) > 254:
        return True
    local = address.rsplit("@", 1)[0]
    return len(local) > 64 or _NO_REPLY_LOCAL.search(local) is not None


def parse_bounce(msg):
    # PULL THE FAILED RECIPIENT, SMTP ERROR AND ORIGINAL IDS OUT OF AN RFC 3464 DSN.
    # DSN VALUES ARE OFTEN FOLDED ACROSS LINES, SO THEY ARE READ AS HEADER BLOCKS
    # AND WHITESPACE-COLLAPSED RATHER THAN MATCHED PER LINE.
    info = {'failed_to': 'unknown', 'error': 'unknown', 'orig_msg_id': 'unknown', 'report_id': 'unknown'}
    try:
        for part in msg.walk():
            ptype = part.get_content_type()
            if ptype == 'message/delivery-status':
                for block in part.get_payload():
                    for key, field in (('failed_to', 'Final-Recipient'), ('error', 'Diagnostic-Code')):
                        value = block.get(field)
                        if value and info[key] == 'unknown':
                            info[key] = ' '.join(str(value).split(';', 1)[-1].split())
            elif ptype in ('message/rfc822', 'text/rfc822-headers'):
                orig = part.get_payload()
                orig = orig[0] if isinstance(orig, list) else email.message_from_string(str(orig))
                info['orig_msg_id'] = orig.get('Message-ID', 'unknown')
                m = re.search(r'\b([0-9A-F]{12})\b', mail_header_decode(orig.get('Subject') or ''))
                if m:
                    info['report_id'] = m.group(1)
    except Exception as e:
        logging.getLogger("Gerologger").debug(f"DSN parse error: {e}")
    return info


def bounce_matches_report(info):
    report = BugReport.objects.filter(report_id=str(info.get('report_id', ''))).only('hunter_email').first()
    return bool(report) and report.hunter_email.lower() == str(info.get('failed_to', '')).lower()


MAX_BODY_CHARS = 262144


def _cap_body(text):
    if text and len(text) > MAX_BODY_CHARS:
        logging.getLogger("Gerologger").warning(
            f"Mail body cut from {len(text)} to {MAX_BODY_CHARS} characters")
        return text[:MAX_BODY_CHARS]
    return text


def _strip_tag_runs(text, opener, replacement):
    lines = text.split('\n')
    for index, line in enumerate(lines):
        if opener not in line:
            continue
        parts = []
        pos = 0
        while True:
            start = line.find(opener, pos)
            if start == -1:
                break
            close = line.find('>', start + len(opener))
            if close == -1:
                break
            parts.append(line[pos:start])
            parts.append(replacement)
            pos = close + 1
        parts.append(line[pos:])
        lines[index] = ''.join(parts)
    return '\n'.join(lines)


def rm_html_tags(text):
    text = text.replace('&nbsp;', '')
    text = _strip_tag_runs(text, '<br', '\n')
    text = _strip_tag_runs(text, '<div', '\n')
    text = _strip_tag_runs(text, '</p', '\n')
    text = _strip_tag_runs(text, '</li', '\n')
    text = _strip_tag_runs(text, '</tr', '\n')
    text = _strip_tag_runs(text, '</h1', '\n')
    text = _strip_tag_runs(text, '</h2', '\n')
    text = _strip_tag_runs(text, '</h3', '\n')
    text = _strip_tag_runs(text, '</h4', '\n')
    text = _strip_tag_runs(text, '</h5', '\n')
    text = _strip_tag_runs(text, '</h6', '\n')
    text = _strip_tag_runs(text, '</blockquote', '\n')
    text = _strip_tag_runs(text, '</table', '\n')
    text = _strip_tag_runs(text, '<', '')

    return text


def extract_email_body(msg):
    # Prefers text/plain over text/html, and within each keeps the last
    # NON-BLANK part seen.
    #
    # Non-blank matters: Apple Mail appends an empty trailing text/plain
    # part after an inline attachment, which used to overwrite the real
    # body with "" and fail every SUBMIT with "Details are too short".
    #
    # Plain-over-html matters: a multipart/alternative message pairs a
    # text/plain branch with a separate multipart/mixed branch holding
    # text/html + the inline attachment. Both texts are non-blank, so
    # picking whichever comes last in msg.walk() picked html half the
    # time -- and stripping tags off content like
    # "the <code>clientId</code> and" glues words together
    # ("theclientIdand") since the surrounding &nbsp; is stripped too.
    plain_body = ""
    html_body = ""
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_maintype() == 'multipart':
                continue
            content_disp = str(part.get("Content-Disposition"))
            if "attachment" in content_disp:
                continue
            content_type = part.get_content_type()
            if content_type not in ('text/plain', 'text/html'):
                continue
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            charset = part.get_content_charset() or 'utf-8'
            try:
                text = payload.decode(charset, errors='ignore')
            except (LookupError, AttributeError):
                text = payload.decode('utf-8', errors='ignore')
            text = _cap_body(text)
            if not text.strip():
                continue
            if content_type == 'text/plain':
                plain_body = text
            else:
                html_body = text
        body = plain_body or html_body
    else:
        payload = msg.get_payload(decode=True)
        if payload is not None:
            charset = msg.get_content_charset() or 'utf-8'
            try:
                body = _cap_body(payload.decode(charset, errors='ignore'))
            except (LookupError, AttributeError):
                body = _cap_body(payload.decode('utf-8', errors='ignore'))
        else:
            body = ""

    return body

# GET SPAM FOLDER NAME DYNAMICALLY
def get_spam_folder(mail):
    try:
        typ, data = mail.list()
        for line in data:
            if isinstance(line, bytes):
                line = line.decode('utf-8')

            if any(keyword in line for keyword in ["Spam", "Junk", "Bin", "Trash"]):
                match = re.search(r'"([^"]+)"$', line)
                if match:
                    return match.group(1)
                else:
                    parts = line.split()
                    return parts[-1].replace('"', '')
    except Exception as e:
        logging.getLogger("Gerologger").warning(f"Failed to detect spam folder: {e}")
    return None


def check_connection_alive(mail):
    try:
        mail.noop()
        return True
    except (imaplib.IMAP4.abort, imaplib.IMAP4.error, OSError, Exception):
        return False

# READ INBOX (UNSEEN) AND PARSE DATA
def read_mail(mail, folder_name='inbox'):
    global ERROR_COUNT
    try:
        # SELECT FOLDER
        try:
            mail.select(folder_name)
        except imaplib.IMAP4.abort as abort_err:
            logging.getLogger("Gerologger").info(f"IMAP connection lost while selecting {folder_name}, will reconnect")
            raise abort_err
        except Exception as e:
            logging.getLogger("Gerologger").warning(f"Failed to select folder {folder_name}: {e}")
            raise e

        data = mail.search(None, 'UNSEEN') # data = mail.search(None, 'ALL')
        mail_ids = data[1]
        id_list = mail_ids[0].split()   

        ERROR_COUNT = 0

        # ITERATE THROUGH LIST OF EMAILS
        if(id_list):
            for i_str in id_list:
                claimed = ''
                try:
                    i = int(i_str)
                    data = bounded_fetch(mail, i, '(INTERNALDATE RFC822)')
                    if data[0] != 'OK':
                        continue
                    for response_part in data:
                        arr = response_part[0]

                        # EMAIL EXISTS
                        if isinstance(arr, tuple):
                            msg = parse_raw_message(arr[1])

                            # DATETIME FORMATTING
                            msg_ts = received_timestamp(data)
                            email_dt = datetime.fromtimestamp(msg_ts)
                            email_date = email_dt.strftime("%Y-%m-%d %H:%M:%S")

                            # PARSE HUNTER NAME, EMAIL, AND SUBJECT
                            hunter_name, hunter_email = parse_sender(msg['from'])
                            
                            # email_subject = msg['subject']
                            email_subject = mail_header_decode(msg['subject'])

                            logging.getLogger("Gerologger").info('============================')
                            logging.getLogger("Gerologger").info(f'NEW EMAIL RECEIVED ({folder_name})!')
                            logging.getLogger("Gerologger").info('Time : ' + str(email_date))
                            logging.getLogger("Gerologger").info('From : ' + str(hunter_email) + ' (' + str(hunter_name) + ')')
                            logging.getLogger("Gerologger").info('Subject : ' + str(email_subject))
                            
                            # DETECT BOUNCE / DELIVERY STATUS NOTIFICATIONS (RFC 3464).
                            # MUST BE HANDLED BEFORE THE SPOOF / RETURN-PATH CHECKS, WHICH
                            # WOULD OTHERWISE SWALLOW THEM AS SPOOFING ATTEMPTS.
                            _return_path = str(msg.get('return-path', '')).strip()
                            _report_type = (msg.get_param('report-type') or '').lower()
                            _is_bounce = (
                                _report_type == 'delivery-status'
                                or bool(re.match(r'mailer-daemon@', hunter_email, re.IGNORECASE))
                                or re.match(r'^<\s*>$', _return_path) is not None
                            )
                            if _is_bounce:
                                b = parse_bounce(msg)
                                logging.getLogger("Gerologger").error(
                                    f"EMAIL DELIVERY FAILED | "
                                    f"BounceFrom: {hunter_email} | "
                                    f"FailedTo: {b['failed_to']} | "
                                    f"ReportID: {b['report_id']} | "
                                    f"Error: {b['error']} | "
                                    f"OriginalMsgID: {b['orig_msg_id']} | "
                                    f"Subject: {email_subject}"
                                )
                                if bounce_matches_report(b) and gerosecure.bounce_alert_allowed(b['report_id']):
                                    geronotify.notify(b['report_id'], b['failed_to'], "EMAIL_BOUNCED", detail=b['error'])
                                else:
                                    logging.getLogger("Gerologger").warning(
                                        f"Bounce not matched to a report's hunter or alert throttled, webhook alert skipped | "
                                        f"ReportID: {b['report_id']} | FailedTo: {b['failed_to']}")
                                continue

                            # AVOID MAIL LOOPS (see loop_sender_reason)
                            _loop = loop_sender_reason(hunter_email, EMAIL, msg.get('Auto-Submitted'))
                            if _loop:
                                logging.getLogger("Gerologger").warning(
                                    f'{_loop}, Ignoring Mail! from={hunter_email}')
                                continue

                            # NO-REPLY EXCLUSIONS
                            if is_no_reply(hunter_email):
                                logging.getLogger("Gerologger").warning('No-reply emails, Ignoring Mail!')
                                continue

                            # SPOOF PREVENTION
                            _spoof = sender_auth_failure(msg, hunter_email)
                            if _spoof:
                                logging.getLogger("Gerologger").warning(_spoof)
                                continue

                            seen, claimed = claim_mail(msg)
                            if seen:
                                logging.getLogger("Gerologger").warning(
                                    f'Already processed, Ignoring Mail! from={hunter_email} '
                                    f'subject={email_subject}')
                                continue

                            # MONITOR SPAM ACTIVITY
                            gerosecure.monitor(hunter_email, int(msg_ts))
                            
                            # CHECK IF EMAIL BLACKLISTED
                            blacklisted, note, inform = gerosecure.check_blacklist(hunter_email)
                            if blacklisted:
                                # NOTIFY USER IF BLACKLISTED (ONLY ONCE)
                                if inform:
                                    payload = ["","","",str(note),""] # ID, TITLE, STATUS, NOTE, SEVERITY
                                    geromailer.write_mail(406, payload, hunter_email,
                                                          in_reply_to=msg['Message-ID'],
                                                          references=msg['References'])
                                    
                                continue
                            
                            # CLASSIFY ACTION AND SEND EMAIL NOTIFICATION
                            payload = ["","","","",""] # ID, TITLE, STATUS, NOTE, SEVERITY
                            code, payload[0] = gerofilter.classify_action(hunter_email, email_subject)

                            # HUNTER SUBMIT REPORT
                            if(code == 201):
                                report_title = str(payload[0]).strip()
                                payload[1] = report_title

                                email_body, report_pdf, reason = read_submission(msg)
                                if not reason and report_pdf is None:
                                    reason = gerofilter.REASON_SUBMIT_NO_PDF

                                atk_type, report_endpoint, report_summary = gerofilter.parse_body(email_body)
                                if not reason:
                                    reason = gerofilter.validate_submit_fields(
                                        report_title, atk_type, report_endpoint, report_summary)

                                logging.getLogger("Gerologger").info('Title : ' + str(report_title))
                                logging.getLogger("Gerologger").info('Type : ' + str(atk_type))
                                logging.getLogger("Gerologger").info('Endpoint : ' + str(report_endpoint))

                                if reason:
                                    logging.getLogger("Gerologger").warning(
                                        '[ERROR 404] Report not valid: ' + reason)
                                    code = 404
                                    payload[0] = ""
                                    payload[3] = reason

                                else:
                                    report_id = generate_id()
                                    payload[0] = report_id

                                    with transaction.atomic():
                                        saveuser(hunter_email, str(hunter_name), 0)
                                        savereport(report_id, hunter_email, email_date,
                                                   report_title, atk_type,
                                                   report_endpoint, report_summary)
                                        stored = gerofilter.store_pdf(
                                            report_id, report_id, report_pdf)
                                    claimed = ''

                                    if not stored:
                                        logging.getLogger("Gerologger").warning(
                                            f'Could not store the submitted PDF for {report_id}')

                                    gerofilter.check_duplicate(report_id)
                                    geronotify.notify(report_title, hunter_email, "NEW_REPORT")

                                    logging.getLogger("Gerologger").info('[CODE 201] Bug Hunter Report Saved Successfully')

                            # HUNTER CHECK STATUS
                            elif(code == 202): 
                                logging.getLogger("Gerologger").info('Report ID: ' + str(payload[0]))
                                report = BugReport.objects.get(report_id=payload[0])

                                payload[1] = report.report_title
                                payload[2] = report.report_status
                                payload[3] = gerocard.build_report_card(report)
                                logging.getLogger("Gerologger").info('[CODE 202] Bug Hunter Check Report Status')
                            
                            # HUNTER UPDATE/AMEND REPORT
                            elif(code == 203):
                                report_id = str(payload[0])
                                logging.getLogger("Gerologger").info('Report ID : ' + str(report_id))

                                update_summary, update_pdf, reason = read_submission(msg)
                                logging.getLogger("Gerologger").info('Update Summary : ' + str(update_summary) + '\n')

                                if not reason and update_pdf is None and len(update_summary) <= 3:
                                    reason = gerofilter.REASON_EMPTY_UPDATE

                                if reason:
                                    payload[1] = BugReport.objects.get(report_id=report_id).report_title
                                    logging.getLogger("Gerologger").warning(
                                        '[ERROR 404] Update not valid: ' + reason)
                                    code = 404
                                    payload[3] = reason

                                else:
                                    with transaction.atomic():
                                        report = BugReport.objects.select_for_update().get(report_id=report_id)
                                        payload[1] = report.report_title

                                        if report.report_status > BOUNTY_CALC_STATUS:
                                            code = 408
                                            payload[2] = report.report_status
                                        elif not (report.report_permission & 4
                                                  or report.report_update_self < gerofilter.SELF_UPDATE_LIMIT):
                                            code = 407
                                        else:
                                            if report.report_permission & 4:
                                                report.report_permission -= 4
                                            else:
                                                report.report_update_self += 1
                                            report.report_update += 1
                                            update_id = report_id + "U" + str(report.report_update)
                                            report.save()
                                            logging.getLogger("Gerologger").info('Update ID : ' + str(update_id))

                                            stored = gerofilter.store_pdf(report_id, update_id, update_pdf)
                                            update_file_flag = 1 if stored else 0
                                            remaining = max(0, gerofilter.SELF_UPDATE_LIMIT - report.report_update_self)
                                            payload[3] = (
                                                f"You have {remaining} of {gerofilter.SELF_UPDATE_LIMIT} "
                                                "self-initiated updates left for this report. Once they are "
                                                "used up, further updates require a request from our team."
                                            )
                                            if update_pdf is not None and not stored:
                                                payload[3] = (payload[3] + " "
                                                              + gerofilter.REASON_PDF_NOT_STORED_UPDATE)
                                                logging.getLogger("Gerologger").warning(
                                                    f'Could not store the update PDF for {update_id}')
                                            save_uan('U', update_id, report_id, email_date, update_summary, update_file_flag)

                                    if code == 203:
                                        claimed = ''
                                        geronotify.notify(report_id, hunter_email, "NEW_UPDATE")
                                        logging.getLogger("Gerologger").info(f'[CODE 203] Bug Hunter Update Saved Successfully (file={update_file_flag})')
                                    else:
                                        logging.getLogger("Gerologger").warning(
                                            f'[ERROR {code}] Update refused for {report_id} after locking the row')

                            # HUNTER APPEAL REPORT
                            elif(code == 204):
                                report_id = str(payload[0])
                                logging.getLogger("Gerologger").info('Report ID : ' + str(report_id))

                                appeal_summary, appeal_pdf, reason = read_submission(msg)
                                logging.getLogger("Gerologger").info('Appeal Summary : ' + str(appeal_summary) + '\n')

                                if not reason and appeal_pdf is None and len(appeal_summary) <= 3:
                                    reason = gerofilter.REASON_EMPTY_APPEAL

                                if reason:
                                    payload[1] = BugReport.objects.get(report_id=report_id).report_title
                                    logging.getLogger("Gerologger").warning(
                                        '[ERROR 404] Appeal not valid: ' + reason)
                                    code = 404
                                    payload[3] = reason

                                else:
                                    with transaction.atomic():
                                        report = BugReport.objects.select_for_update().get(report_id=report_id)
                                        payload[1] = report.report_title

                                        if not report.report_permission & 2:
                                            code = 403
                                        elif report.report_appeal >= gerofilter.APPEAL_LIMIT:
                                            code = 409
                                        else:
                                            report.report_appeal += 1
                                            report.report_permission -= 2
                                            appeal_id = report_id + "A" + str(report.report_appeal)
                                            report.save()
                                            logging.getLogger("Gerologger").info('Appeal ID : ' + str(appeal_id))

                                            stored = gerofilter.store_pdf(report_id, appeal_id, appeal_pdf)
                                            appeal_file = 1 if stored else 0
                                            appeals_left = max(0, gerofilter.APPEAL_LIMIT - report.report_appeal)
                                            payload[3] = (
                                                f"You have {appeals_left} of {gerofilter.APPEAL_LIMIT} appeals "
                                                "left for this report. Once they are used up, our standing "
                                                "determination becomes final."
                                            )
                                            if appeal_pdf is not None and not stored:
                                                payload[3] = (payload[3] + " "
                                                              + gerofilter.REASON_PDF_NOT_STORED_UPDATE)
                                                logging.getLogger("Gerologger").warning(
                                                    f'Could not store the appeal PDF for {appeal_id}')
                                            save_uan('A', appeal_id, report_id, email_date, appeal_summary, appeal_file)

                                    if code == 204:
                                        claimed = ''
                                        geronotify.notify(report_id, hunter_email, "NEW_APPEAL")
                                        logging.getLogger("Gerologger").info('[CODE 204] Bug Hunter Appeal Received Successfully')
                                    else:
                                        logging.getLogger("Gerologger").warning(
                                            f'[ERROR {code}] Appeal refused for {report_id} after locking the row')

                            # HUNTER AGREE
                            elif(code == 205):
                                report_id = str(payload[0])
                                logging.getLogger("Gerologger").info('Report ID: ' + str(report_id))

                                with transaction.atomic():
                                    report = BugReport.objects.select_for_update().get(report_id=report_id)
                                    payload[1] = report.report_title

                                    if (report.report_status != BOUNTY_CALC_STATUS
                                            or not report.report_permission & 2):
                                        code = 403
                                        payload[2] = report.report_status
                                    else:
                                        report.report_permission -= 2
                                        report.report_status += 1
                                        report.save()
                                        payload[2] = report.report_status
                                        claimed = ''

                                if code == 205:
                                    geronotify.notify(report_id, hunter_email, "NEW_AGREE")
                                    logging.getLogger("Gerologger").info('[CODE 205] Bug Hunter Agree Received Successfully')
                                else:
                                    logging.getLogger("Gerologger").warning(
                                        f'[ERROR {code}] Agree refused for {report_id}: '
                                        'the bounty decision is no longer open')

                            # HUNTER SUBMITTED NDA
                            elif(code == 206):
                                report_id = str(payload[0])
                                logging.getLogger("Gerologger").info('Report ID: ' + str(report_id))

                                nda_summary, nda_pdf, reason = read_submission(msg)
                                logging.getLogger("Gerologger").info('NDA Summary : ' + str(nda_summary) + '\n')

                                if not reason and nda_pdf is None and len(nda_summary) <= 3:
                                    reason = gerofilter.REASON_EMPTY_UPDATE

                                if reason:
                                    payload[1] = BugReport.objects.get(report_id=report_id).report_title
                                    logging.getLogger("Gerologger").warning(
                                        '[ERROR 404] Data submission not valid: ' + reason)
                                    code = 404
                                    payload[3] = reason

                                else:
                                    with transaction.atomic():
                                        report = BugReport.objects.select_for_update().get(report_id=report_id)
                                        payload[1] = report.report_title

                                        if not report.report_permission & 1:
                                            code = 403
                                        else:
                                            report.report_nda += 1
                                            report.report_permission -= 1
                                            nda_id = report_id + "N" + str(report.report_nda)
                                            report.save()
                                            logging.getLogger("Gerologger").info('NDA ID : ' + str(nda_id))

                                            stored = gerofilter.store_pdf(report_id, nda_id, nda_pdf)
                                            nda_file_flag = 1 if stored else 0
                                            save_uan('N', nda_id, report_id, email_date, nda_summary, nda_file_flag)
                                            if nda_pdf is None:
                                                code = 209
                                            elif not stored:
                                                payload[3] = gerofilter.REASON_PDF_NOT_STORED_DATA
                                                logging.getLogger("Gerologger").warning(
                                                    f'Could not store the data PDF for {nda_id}')

                                    if code in (206, 209):
                                        claimed = ''
                                        geronotify.notify(report_id, hunter_email, "NEW_NDA")
                                        logging.getLogger("Gerologger").info('[CODE 206] Bug Hunter NDA Received Successfully')
                                    else:
                                        logging.getLogger("Gerologger").warning(
                                            f'[ERROR {code}] Data submission refused for {report_id} after locking the row')

                            # HUNTER CHECK SCORE
                            elif(code == 207):
                                logging.getLogger("Gerologger").info('Hunter Score: ' + str(payload[0]))
                                payload[3] = payload[0]
                                logging.getLogger("Gerologger").info("[CODE 207] Bug Hunter Check Score Successfully")

                            # HUNTER CHECK ALL STATUS
                            elif(code == 208):
                                rows = payload[0]
                                payload[3] = ''.join(rows)
                                payload[0] = str(len(rows))
                                logging.getLogger("Gerologger").info('Hunter Reports (' + payload[0] + '):\n' + payload[3])
                                logging.getLogger("Gerologger").info("[CODE 208] Bug Hunter Check All Status Successfully")

                            elif(code == 211):
                                report_id = str(payload[0])
                                logging.getLogger("Gerologger").info('Report ID : ' + str(report_id))

                                comment_body = rm_html_tags(extract_email_body(msg)).strip()

                                if len(comment_body) <= 3:
                                    payload[1] = BugReport.objects.get(report_id=report_id).report_title
                                    logging.getLogger("Gerologger").warning(
                                        '[ERROR 404] Comment not valid: '
                                        + gerofilter.REASON_EMPTY_COMMENT)
                                    code = 404
                                    payload[3] = gerofilter.REASON_EMPTY_COMMENT

                                else:
                                    with transaction.atomic():
                                        report = BugReport.objects.select_for_update().get(report_id=report_id)
                                        payload[1] = report.report_title

                                        if report.report_status not in gerofilter.COMMENT_STATUSES:
                                            code = 413
                                            payload[2] = report.report_status
                                        elif report.report_hunter_comment >= gerofilter.COMMENT_LIMIT:
                                            code = 411
                                        else:
                                            report.report_hunter_comment += 1
                                            comment_id = report_id + "C" + str(report.report_hunter_comment)
                                            report.save()
                                            logging.getLogger("Gerologger").info('Comment ID : ' + str(comment_id))

                                            save_comment(comment_id, report_id, email_date, comment_body)
                                            payload[3] = comment_body

                                    if code == 211:
                                        claimed = ''
                                        geronotify.notify(report_id, hunter_email, "NEW_COMMENT")
                                        logging.getLogger("Gerologger").info('[CODE 211] Bug Hunter Comment Received Successfully')
                                    else:
                                        logging.getLogger("Gerologger").warning(
                                            f'[ERROR {code}] Comment refused for {report_id} after locking the row')

                            elif(code == 212):
                                report_id = str(payload[0])
                                logging.getLogger("Gerologger").info('Report ID : ' + str(report_id))

                                with transaction.atomic():
                                    report = BugReport.objects.select_for_update().get(report_id=report_id)
                                    payload[1] = report.report_title

                                    if report.report_status not in gerofilter.WITHDRAW_STATUSES:
                                        code = 412
                                        payload[2] = report.report_status
                                    else:
                                        report.report_status = 0
                                        report.report_permission = 0
                                        report.last_email_code = 212
                                        report.last_email_note = "Withdrawn by the hunter"
                                        report.save()
                                        payload[2] = report.report_status
                                        claimed = ''

                                if code == 212:
                                    geronotify.notify(report_id, hunter_email, "REPORT_WITHDRAWN")
                                    logging.getLogger("Gerologger").info('[CODE 212] Report Withdrawn by the Bug Hunter')
                                else:
                                    logging.getLogger("Gerologger").warning(
                                        f'[ERROR 412] Withdraw refused for {report_id} after locking the row')

                            elif(code == 210):
                                payload[3] = payload[0]
                                payload[0] = ""
                                logging.getLogger("Gerologger").info(
                                    f'[CODE 210] Sent the command list to {hunter_email}')

                            elif(code == 410):
                                payload[0] = ""
                                payload[3] = ""
                                logging.getLogger("Gerologger").info(
                                    f'[CODE 410] No reports on record for {hunter_email}')

                            # INVALID REPORT ID
                            elif(code == 411):
                                report = BugReport.objects.get(report_id=payload[0])
                                payload[1] = report.report_title
                                logging.getLogger("Gerologger").warning(
                                    f'[ERROR 411] Comment limit reached for {payload[0]}')

                            elif(code == 412):
                                report = BugReport.objects.get(report_id=payload[0])
                                payload[1] = report.report_title
                                payload[2] = report.report_status
                                logging.getLogger("Gerologger").warning(
                                    f'[ERROR 412] Withdraw refused for {payload[0]}: '
                                    'the report has moved past In Review')

                            elif(code == 413):
                                report = BugReport.objects.get(report_id=payload[0])
                                payload[1] = report.report_title
                                payload[2] = report.report_status
                                logging.getLogger("Gerologger").warning(
                                    f'[ERROR 413] Questions closed for {payload[0]}: '
                                    f'the report is at stage {report.report_status}')

                            elif(code == 405):
                                logging.getLogger("Gerologger").warning('[ERROR 405] Report ID not valid')

                            # USER NOT AUTHORIZED
                            elif(code == 403):
                                logging.getLogger("Gerologger").warning('[ERROR 403] User are not authorized!')

                            elif(code in (407, 408, 409)):
                                report = BugReport.objects.get(report_id=payload[0])
                                payload[1] = report.report_title
                                if code == 407:
                                    reason = "self-initiated update allowance exhausted, an amend request is needed"
                                elif code == 408:
                                    payload[2] = report.report_status
                                    reason = "the report has moved past Bounty Calculation"
                                else:
                                    reason = "appeal limit reached, the standing determination is final"
                                logging.getLogger("Gerologger").warning(
                                    f'[ERROR {code}] Hunter submission refused for {payload[0]}: {reason}')

                            # INVALID REPORT FORMAT
                            else:
                                logging.getLogger("Gerologger").warning(
                                    '[ERROR 404] Command not recognised in subject')
                                payload[3] = str(payload[0]).strip() or gerofilter.REASON_UNKNOWN_COMMAND
                                payload[0] = ""

                            logging.getLogger("Gerologger").info('============================')
                            geromailer.write_mail(code, payload, hunter_email,
                                                  in_reply_to=msg['Message-ID'],
                                                  references=msg['References'])

                except Exception as e:
                    release_fingerprint(claimed)
                    logging.getLogger("Gerologger").error(f"Error processing email ID {i}: {str(e)}")
                    continue
                        
        else:
            logging.getLogger("Gerologger").debug(f'No new email in {folder_name}...')            

    except imaplib.IMAP4.abort as abort_err:
        logging.getLogger("Gerologger").info(f"IMAP connection aborted for {folder_name}, will reconnect")
        raise abort_err
    except Exception as e:
        logging.getLogger("Gerologger").error(f"Failed to read mail from {folder_name} = " + str(e) + "("  + str(ERROR_COUNT) + ")")
        ERROR_COUNT+=1
        raise e


# PARSE COMPANY REQUEST geroparser.request(id, note, 701/702/703)
def company_action(id, note, code):
    allowed = {701: (2, 3, 4), 702: (5,), 703: (6,), 705: (6,), 704: (6,)}
    with transaction.atomic():
        report = BugReport.objects.select_for_update().get(report_id=id)
        if report.report_status not in allowed.get(code, ()):
            return False
        if code == 701:
            report.report_permission |= 4
        elif code == 702:
            report.report_permission |= 2
            report.report_calc_sent_at = timezone.now()
        elif code in (703, 705):
            report.report_permission |= 1
        elif code == 704:
            hunter = BugHunter.objects.get(hunter_email=report.hunter_email)
            report.report_status = 7
        report.last_email_code = code
        report.last_email_note = note or ''
        report.save()
        payload = [id, report.report_title, report.report_status, note, report.report_severity]
        destination = report.hunter_email

        def notify():
            if code == 704:
                gerocert.gerocert.generate(id, hunter.hunter_username, int(report.report_severity))
            geromailer.write_mail(code, payload, destination)

        transaction.on_commit(notify)
    return True

def check_mailbox_status():
    global MAILBOX_READY
        
    return MAILBOX_READY


def check_auto_agree():
    now = timezone.now()

    for candidate in BugReport.objects.filter(report_status=BOUNTY_CALC_STATUS):
        try:
            due = candidate.auto_accept_at
            if due is None or due > now:
                continue

            with transaction.atomic():
                report = BugReport.objects.select_for_update().get(report_id=candidate.report_id)
                due = report.auto_accept_at
                if due is None or due > now:
                    continue
                report.report_permission -= 2
                report.report_status += 1
                report.save()

            payload = [report.report_id, report.report_title, report.report_status,
                       "", report.report_severity]
            geromailer.write_mail(302, payload, report.hunter_email)
            geronotify.notify(report.report_id, report.hunter_email, "NEW_AGREE")
            logging.getLogger("Gerologger").info(
                f"[AUTO-AGREE] {report.report_id} advanced to Bounty in Process "
                f"({APPEAL_WINDOW_DAYS}d appeal window elapsed)")

        except Exception as e:
            logging.getLogger("Gerologger").error(
                f"Auto-agree check failed for {candidate.report_id}: {e}")

def _renew_session(mail, mailbox):
    if mail:
        try:
            mail.logout()
        except Exception:
            try:
                mail.shutdown()
            except Exception:
                pass
    renewed = _connect(mailbox)
    renewed.login(EMAIL, PWD)
    logging.getLogger("Gerologger").info("IMAP session renewed.")
    return renewed


# RUN GEROMAIL MODULES
def run():
    global EMAIL, PWD, MAILBOX_READY, PARSER_RUNNING, IMAP_SERVER, IMAP_PORT

    if PARSER_RUNNING:
        logging.getLogger("Gerologger").warning("Geroparser already started.")
        return

    PARSER_RUNNING = True
    MAILBOX_READY = False
    mail = None

    try:
        while True:
            mailbox = MailBox.objects.get(mailbox_id=1)
            if mailbox.email and mailbox.password:
                break
            logging.getLogger("Gerologger").debug("Waiting for Mailbox Setup...")
            time.sleep(5)

        EMAIL       = mailbox.email
        PWD         = mailbox.password
        IMAP_SERVER = mailbox.mailbox_imap
        IMAP_PORT   = mailbox.mailbox_imap_port

        mail = _connect(mailbox)
        mail.login(EMAIL, PWD)
        MAILBOX_READY = True
        logging.getLogger("Gerologger").info("Geroparser connected to mailbox.")

        if mailbox.mailbox_status == 0:
            mailbox.mailbox_status = 1
            mailbox.save()

        folders_to_scan = ['inbox']
        spam_folder = get_spam_folder(mail)
        if spam_folder:
            folders_to_scan.append(spam_folder)

        session_start_time = time.time()
        loop_count = 0
        renewals = 0
        while PARSER_RUNNING:
            loop_count += 1
            if loop_count % 30 == 0:
                logging.getLogger("Gerologger").info(f"Geroparser Loop Count: {loop_count}")

            if time.time() - session_start_time > 10800:
                logging.getLogger("Gerologger").info("Session timeout (3 hours). Reconnecting...")
                return

            if not check_connection_alive(mail):
                logging.getLogger("Gerologger").info("Connection health check failed, renewing session...")
                renewals += 1
                if renewals > MAX_RENEWALS:
                    logging.getLogger("Gerologger").warning(
                        "IMAP session could not be kept alive, reconnecting from scratch.")
                    return
                try:
                    mail = _renew_session(mail, mailbox)
                except Exception as e:
                    logging.getLogger("Gerologger").info(f"IMAP session renewal failed, reconnecting: {e}")
                    return

            polled = False
            try:
                for folder in folders_to_scan:
                    if folder != 'inbox' and (loop_count % 30 != 0):
                        continue
                    read_mail(mail, folder)
                polled = True
            except (imaplib.IMAP4.abort, OSError) as e:
                logging.getLogger("Gerologger").info(f"IMAP connection lost during poll, renewing session: {e}")
                renewals += 1
                if renewals > MAX_RENEWALS:
                    logging.getLogger("Gerologger").warning(
                        "IMAP session could not be kept alive, reconnecting from scratch.")
                    return
                try:
                    mail = _renew_session(mail, mailbox)
                except Exception as renew_error:
                    logging.getLogger("Gerologger").info(f"IMAP session renewal failed, reconnecting: {renew_error}")
                    return

            if polled:
                renewals = 0
                check_auto_agree()

            if loop_count % 2880 == 0:
                try:
                    sweep_processed_mail()
                except Exception as e:
                    logging.getLogger("Gerologger").warning(
                        f"ProcessedMail sweep failed: {e}")

            try:
                connection.close()
            except Exception as e:
                logging.getLogger("Gerologger").debug(f"DB connection close warning: {e}")

            time.sleep(30)

    finally:
        MAILBOX_READY = False
        PARSER_RUNNING = False
        if mail:
            try:
                mail.logout()
            except Exception:
                pass

def missing_submission_files(report):
    targets = []
    report_id = report.report_id

    report_name = report_id + ".pdf"
    if not os.path.isfile(os.path.join(MEDIA_ROOT, report_id, report_name)):
        targets.append((report_id, None, None))

    rows = (
        ("U", BugReportUpdate.objects.filter(report_id=report_id, update_file=1),
         "update_id", "update_datetime"),
        ("A", BugReportAppeal.objects.filter(report_id=report_id, appeal_file=1),
         "appeal_id", "appeal_datetime"),
        ("N", BugReportNDA.objects.filter(report_id=report_id, nda_file=1),
         "nda_id", "nda_datetime"),
    )
    for kind, queryset, id_field, date_field in rows:
        for row in queryset:
            file_id = getattr(row, id_field)
            if not os.path.isfile(os.path.join(MEDIA_ROOT, report_id, file_id + ".pdf")):
                targets.append((file_id, kind, getattr(row, date_field)))

    return targets


# RECOVER LOSS FILES
def recover_loss_file_handler(BUGREPORTS):
    success = 0
    failed = 0
    logging.getLogger("Gerologger").info("Troubleshoot Started: RECOVER LOSS REPORT FILES")

    for report in BUGREPORTS:
        if report.report_status != 0: #EXCLUDE INVALID REPORTS
            for file_id, kind, when in missing_submission_files(report):
                logging.getLogger("Gerologger").info("Recovering = " + str(file_id) + ".pdf")
                if recover_loss_file(file_id, kind, when):
                    success += 1
                else:
                    failed += 1

    total = success + failed
    if total == 0 :
        logging.getLogger("Gerologger").info("NO LOSS REPORT FILES")
    else:
        success_rate = int(success / total * 100)
        logging.getLogger("Gerologger").info("RECOVERED " + str(success) + " / " + str(total) + " LOSS REPORT FILES")
        logging.getLogger("Gerologger").info("SUCCESS RATE: " +  str(success_rate) + "%")


def _recovery_subject(subject):
    decoded = str(email.header.make_header(decode_header(subject)))
    decoded = normalize('NFKC', decoded).strip()
    return re.sub(r'^(?:(?:re|fw|fwd):\s*)+', '', decoded, flags=re.IGNORECASE)


def _closest_message(mail, id_list, when, hunter_email, subjects):
    best = None
    best_distance = None
    target = when.timestamp() if when is not None else None
    expected = {_recovery_subject(subject) for subject in subjects}
    for raw_id in sorted(set(id_list), key=int):
        try:
            status, rows = bounded_fetch(mail, int(raw_id))
            if status != 'OK':
                continue
            for row in rows:
                if not isinstance(row, tuple) or not isinstance(row[1], bytes):
                    continue
                msg = parse_raw_message(row[1])
                if (len(msg.get_all('from', [])) != 1
                        or len(msg.get_all('subject', [])) != 1
                        or parse_sender(msg.get('from'))[1].strip().casefold() != hunter_email.strip().casefold()
                        or _recovery_subject(msg.get('subject', '')) not in expected):
                    continue
                distance = abs(message_timestamp(msg) - target) if target is not None else 0
                if best_distance is None or distance <= best_distance:
                    best, best_distance = msg, distance
        except (ValueError, TypeError, IndexError, imaplib.IMAP4.error):
            continue
    return best


def recover_loss_file(id, type, when=None):
    report_id = str(id[:12])
    recover = False

    # Ensure report folder exists before anything else
    fileDir = os.path.join(MEDIA_ROOT, report_id)
    os.makedirs(fileDir, exist_ok=True)

    report = BugReport.objects.get(report_id=report_id)
    hunter_email = str(report.hunter_email)
    report_title = str(report.report_title).replace('\r\n','')

    mailbox = MailBox.objects.get(mailbox_id=1)
    EMAIL       = normalize('NFKC', str(mailbox.email))
    PWD         = normalize('NFKC', str(mailbox.password))
    TYPE        = mailbox.mailbox_type
    IMAP_SERVER = normalize('NFKC', str(mailbox.mailbox_imap))
    IMAP_PORT   = mailbox.mailbox_imap_port

    try:
        # LOGIN TO IMAP / MAIL SERVER
        mail = _connect(mailbox)
        mail.login(EMAIL,PWD)

        # READ DATA FROM INBOX
        mail.select('inbox')
        safe_email = _sanitize_imap_string(hunter_email)
        safe_title = _sanitize_imap_string(report_title)
        safe_id = _sanitize_imap_string(report_id)
        subjects = {
            None: ["SUBMIT_" + safe_title],
            "U": ["UPDATE_" + safe_id],
            "A": ["APPEAL_" + safe_id],
            "N": ["DATA_" + safe_id, "NDA_" + safe_id],
        }[type]

        id_list = []
        for subject in subjects:
            if TYPE == "1":
                SEARCH = "from:" + safe_email + " subject:" + subject
                data = mail.search(None, r'X-GM-RAW "'+SEARCH+'"')
            else:
                SEARCH = '(FROM "' + safe_email + '" SUBJECT "' + subject + '")'
                data = mail.search(None, SEARCH)

            mail_ids = data[1]
            id_list.extend(mail_ids[0].split())

        # ITERATE THROUGH LIST OF EMAILS
        if(id_list):
            expected = {
                None: ['SUBMIT_' + report_title],
                'U': ['UPDATE_' + report_id],
                'A': ['APPEAL_' + report_id],
                'N': ['DATA_' + report_id, 'NDA_' + report_id],
            }[type]
            msg = _closest_message(mail, id_list, when, hunter_email, expected)
            if msg is not None:
                recover = gerofilter.validate_attachment(msg, id, MEDIA_ROOT)
        else:
            logging.getLogger("Gerologger").error('SEARCHED EMAIL NOT FOUND = ' + str(SEARCH))  

        mail.logout()  

    except Exception as e:
        logging.getLogger("Gerologger").error("Failed to Login = " + str(e))

    if recover:
        logging.getLogger("Gerologger").info("Recovery Successful = " + str(id))
    else:
        logging.getLogger("Gerologger").error("Recovery Failed = " + str(id))

    return recover