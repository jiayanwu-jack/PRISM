"""Validate Cloud Run IAP's signed identity, never unsigned identity headers."""
from functools import lru_cache
import os
import re
import time


def validate_configuration():
    audience = os.getenv('PRISM_IAP_AUDIENCE', '')
    if not re.fullmatch(r'/projects/\d+/locations/[a-z0-9-]+/services/[a-z0-9-]+', audience):
        raise ValueError('Configure the exact Cloud Run IAP audience before serving PRISM.')
    from prism.access import emails
    if not emails('PRISM_ADMIN_EMAILS'):
        raise ValueError('Configure the approved PRISM administrators.')
    return audience


@lru_cache(maxsize=256)
def verified_identity(assertion, audience):
    from google.auth.transport.requests import Request
    from google.oauth2.id_token import verify_token
    claims = verify_token(assertion, Request(), audience=audience,
                          certs_url='https://www.gstatic.com/iap/verify/public_key')
    if (claims.get('iss') != 'https://cloud.google.com/iap' or not claims.get('sub')
            or not claims.get('email') or not claims.get('exp')):
        raise ValueError('Invalid IAP identity.')
    return claims['email'], float(claims['exp'])


def resolve_assertion(assertion):
    """Validate a current signed assertion, including cached assertions' expiry."""
    from prism.access import resolve_identity
    if not assertion:
        raise ValueError('Open PRISM through its protected Google Cloud address.')
    try:
        email, expires = verified_identity(assertion, validate_configuration())
        if expires <= time.time():
            raise ValueError('Expired IAP identity.')
        # IAP's cryptographically verified Google identity establishes email ownership.
        return resolve_identity({'email': email, 'exp': expires, 'email_verified': True})
    except Exception:
        raise ValueError('Your Google sign-in could not be verified. Reopen PRISM.') from None


def browser_identity():
    import streamlit as st
    from prism.iap_refresh import ASSERTION
    # WebSocket handshake headers do not change during Streamlit reruns. A fresh
    # HTTP request through IAP renews the assertion without replacing the socket.
    assertion = st.session_state.get(ASSERTION) or st.context.headers.get('X-Goog-IAP-JWT-Assertion', '')
    principal = resolve_assertion(assertion)
    previous = st.session_state.get('prism:identity')
    if st.session_state.get(ASSERTION) and previous and principal.email != previous:
        raise ValueError('Your Google account changed. Reopen PRISM to continue.')
    return principal
