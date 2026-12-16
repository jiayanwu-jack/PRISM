"""Free, non-sending SMTP checks followed by explicitly selected paid fallbacks."""
import ipaddress
import re
import smtplib
import socket
import uuid

import dns.exception
import dns.resolver

from .config import contact_providers
from .domain import now, valid_email
from .providers import SearchStopped, UsageLimitReached


CONCLUSIVE = {'smtp_verified', 'provider_verified', 'invalid', 'rejected', 'no_mail_service'}


class SmtpVerifier:
    def __init__(self, *, timeout=3.5, check_running=lambda: None):
        self.timeout, self.check_running = timeout, check_running
        self.resolver = dns.resolver.Resolver()
        self.resolver.cache = dns.resolver.Cache()
        self.results = {}

    @staticmethod
    def result(status, detail):
        return {'verification_status': status, 'verification_method': 'SMTP',
                'verification_detail': detail, 'verified_at': now()}

    def routes(self, domain):
        try:
            records = self.resolver.resolve(domain, 'MX', lifetime=self.timeout)
            return list(dict.fromkeys(str(r.exchange).rstrip('.') for r in sorted(records, key=lambda r: r.preference)
                if str(r.exchange) != '.'))  # A sole null MX yields no route.
        except dns.resolver.NoAnswer:
            # RFC 5321 permits an implicit route when MX is absent.
            for record_type in ('A', 'AAAA'):
                try:
                    self.resolver.resolve(domain, record_type, lifetime=self.timeout)
                    return [domain]
                except dns.resolver.NoAnswer:
                    continue
            return []

    @staticmethod
    def recipient(smtp, address):
        code, response = smtp.rcpt(address)
        detail = response.decode('utf-8', errors='replace') if isinstance(response, bytes) else str(response)
        if code in {250, 251}:
            return 'accepted', detail
        if code in {550, 551, 553} and re.search(
                r'\b5\.1\.1\b|user unknown|unknown user|no such (?:user|recipient)|mailbox (?:not found|does not exist)', detail, re.I):
            return 'rejected', detail
        return 'unknown', detail

    def probe(self, host, address):
        smtp = None
        try:
            addresses = socket.getaddrinfo(host, 25, type=socket.SOCK_STREAM)
            if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
                return self.result('unknown', 'SMTP mail route is not a public server.')
            smtp = smtplib.SMTP(timeout=self.timeout)
            smtp.connect(addresses[0][4][0], 25)
            smtp.ehlo_or_helo_if_needed()
            if smtp.mail('')[0] != 250:
                return self.result('unknown', 'SMTP probe envelope was not accepted.')
            self.check_running()
            outcome, detail = self.recipient(smtp, address)
            if outcome == 'rejected':
                return self.result('rejected', 'Mailbox rejected: ' + detail[:200])
            if outcome != 'accepted':
                return self.result('unknown', 'SMTP mailbox check was inconclusive: ' + detail[:200])
            smtp.rset()
            if smtp.mail('')[0] != 250:
                return self.result('mx_valid_unverified', 'Mailbox accepted, but the catch-all check was unavailable.')
            self.check_running()
            dummy = '_prism_probe_' + uuid.uuid4().hex + '@' + address.rsplit('@', 1)[1]
            catch_all, _ = self.recipient(smtp, dummy)
            if catch_all == 'accepted':
                return self.result('accept_all', 'Domain accepts arbitrary addresses; this mailbox remains unconfirmed.')
            if catch_all == 'rejected':
                return self.result('smtp_verified', 'Mailbox accepted and a random recipient rejected. No message was sent.')
            return self.result('mx_valid_unverified', 'Mailbox accepted, but catch-all behaviour could not be determined.')
        except (OSError, smtplib.SMTPException):
            return self.result('unknown', 'SMTP connection was unavailable or timed out.')
        finally:
            if smtp is not None:
                smtp.close()  # Never issue DATA or send a message.

    def verify(self, address):
        address = str(address or '').strip().casefold()
        self.check_running()
        if address in self.results:
            return dict(self.results[address])
        result = self.result('unknown', 'SMTP mailbox check was inconclusive.')
        if not valid_email(address):
            result = self.result('invalid', 'Malformed email address.')
        else:
            try:
                hosts = self.routes(address.rsplit('@', 1)[1])
                if not hosts:
                    result = self.result('no_mail_service', 'Domain has no mail route or explicitly declines email.')
                for host in hosts[:2]:
                    self.check_running()
                    result = self.probe(host, address)
                    if result['verification_status'] in CONCLUSIVE | {'accept_all'}:
                        break
            except dns.resolver.NXDOMAIN:
                result = self.result('no_mail_service', 'Email domain does not exist.')
            except dns.exception.DNSException:
                result = self.result('unknown', 'DNS mail-route lookup was unavailable or timed out.')
        self.results[address] = result
        return dict(result)


def verify_email(person, providers):
    address = str(person.get('email') or '').strip()
    if not address:
        return {**person, 'research_note': 'No email to verify.'}
    check_running = getattr(providers, 'check_running', lambda: None)
    verifier = getattr(providers, '_smtp_verifier', None)
    try:
        if verifier is None:
            verifier = providers._smtp_verifier = SmtpVerifier(check_running=check_running)
        free = verifier.verify(address)
    except (dns.exception.DNSException, OSError):
        free = SmtpVerifier.result('unknown', 'Free SMTP verification was unavailable.')
    attempts = [{'method': 'SMTP', **free}]
    chosen = free
    if free['verification_status'] not in CONCLUSIVE and providers.config.get('paid_enrichment'):
        for provider, setting in contact_providers(providers.config):
            if not providers.config.get(setting) or not providers.settings.key(provider):
                continue
            check_running()
            try:
                if provider == 'Hunter':
                    data = providers.hunter('email-verifier', email=address)
                    raw = str(data.get('status') or '').casefold()
                    status = {'valid': 'provider_verified', 'deliverable': 'provider_verified', 'invalid': 'invalid',
                        'undeliverable': 'invalid', 'accept_all': 'accept_all', 'risky': 'accept_all'}.get(raw, 'unknown')
                else:
                    data = providers.apollo(person, email=address)
                    raw = str(data.get('email_status') or '').casefold()
                    matching = str(data.get('email') or '').strip().casefold() == address.casefold()
                    status = {'verified': 'provider_verified', 'invalid': 'invalid', 'unavailable': 'unknown'}.get(raw, 'unknown') if matching else 'unknown'
                    if not matching:
                        raw = 'No verification returned for the requested address'
                attempt = {'verification_status': status, 'verification_method': provider,
                    'verification_detail': raw or 'No conclusive result', 'verified_at': now()}
            except SearchStopped:
                raise
            except (ValueError, OSError) as exc:
                # A failed optional provider must not discard the completed free check.
                attempt = {'verification_status': 'unknown', 'verification_method': provider,
                    'verification_detail': 'Provider unavailable or request allowance reached', 'verified_at': now()}
                if isinstance(exc, UsageLimitReached) and callable(getattr(providers, 'warning', None)):
                    providers.warning(str(exc))
            attempts.append({'method': provider, **attempt})
            if attempt['verification_status'] in CONCLUSIVE:
                chosen = attempt
                break
            if chosen['verification_status'] == 'unknown' and attempt['verification_status'] == 'accept_all':
                chosen = attempt
    detail = ' · '.join(a['method'] + ': ' + a['verification_detail'] for a in attempts)
    return {**person, **chosen, 'verification_detail': detail, 'email_verification_attempts': attempts}
