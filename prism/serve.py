"""Cloud web entry point. Validate deployment inputs before serving any UI."""
import os
from pathlib import Path
import sys
import tomllib
from urllib.parse import urlsplit

APP_SCRIPT = Path(__file__).resolve().parents[1] / 'streamlit_app.py'


def create_iap_app():
    import streamlit as st
    from starlette.routing import Route
    from prism.iap_refresh import PATH, refresh_route
    from prism.idle import PAUSED_PATH, paused_route

    return st.App(str(APP_SCRIPT), routes=[Route(PATH, refresh_route), Route(PAUSED_PATH, paused_route)])


def validate_auth_file(path):
    from prism.access import emails
    try:
        auth = tomllib.loads(Path(path).read_text(encoding='utf-8'))['auth']
        redirect = urlsplit(auth['redirect_uri'])
        valid = (redirect.scheme == 'https' and redirect.hostname and redirect.path == '/oauth2callback'
                 and not redirect.username and not redirect.password and not redirect.query and not redirect.fragment
                 and len(auth['cookie_secret']) >= 32 and auth['client_id'] and auth['client_secret']
                 and auth['server_metadata_url'] == 'https://accounts.google.com/.well-known/openid-configuration')
        if not valid or not emails('PRISM_ADMIN_EMAILS'):
            raise ValueError()
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError('Configure the approved accounts and a valid Google OIDC secret file with the HTTPS app callback URL.') from None


def main():
    from prism.runtime import configure
    from prism.access import cloud_mode, public_access
    configure()
    args = [sys.executable, '-m', 'streamlit', 'run', str(APP_SCRIPT),
            '--server.address=0.0.0.0', '--server.port=' + os.getenv('PORT', '8080'),
            '--server.headless=true', '--server.enableCORS=true', '--server.enableXsrfProtection=true',
            '--server.enableWebsocketCompression=true',  # Tables travel as long, repetitive text.
            '--client.showErrorDetails=none']
    if cloud_mode() and not public_access():
        from prism.access import iap_auth
        if iap_auth():
            from prism.iap import validate_configuration
            validate_configuration()
            create_iap_app().run(config={
                'server.address': '0.0.0.0', 'server.port': int(os.getenv('PORT', '8080')),
                'server.headless': True, 'server.enableCORS': True,
                'server.enableXsrfProtection': True, 'client.showErrorDetails': 'none',
                'server.enableWebsocketCompression': True,
            })
            return
        else:
            path = os.getenv('PRISM_AUTH_FILE', '/etc/prism-auth/secrets.toml')
            validate_auth_file(path)
            args.append('--secrets.files=' + path)
    os.execv(sys.executable, args)


if __name__ == '__main__':
    main()
