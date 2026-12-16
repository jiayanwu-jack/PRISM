# PRISM

PRISM is a Streamlit application for organising a startup competition. It supports founder and judge sourcing, invitation preparation, judge-panel matching and pitch-deck evaluation.

## Run locally

Use Python 3.12. Create and activate a virtual environment, then run:

```sh
python -m pip install -r requirements.txt
python build_assets.py
python -m streamlit run streamlit_app.py
```

Streamlit listens on 127.0.0.1:8516 by default. PRISM creates a fresh local SQLite store. Set `PRISM_RUNTIME_DIR` to an absolute path if you want to use a different location. Configure research and evaluation providers in the app before running workflows that call external APIs.

The template generator produces blank Excel import templates and a sample Word invitation. The optional Windows Outlook helper can be built locally with `python desktop_helper/build.py` on Windows with .NET Framework installed. This distribution has no configured online Outlook relay.

The Dockerfile generates the templates during the build. For self-hosting, configure your own database and authentication. Keep credentials and application data in your deployment environment.
