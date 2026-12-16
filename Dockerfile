FROM python:3.12-slim-bookworm AS application_source
WORKDIR /source
ARG PRISM_INCLUDE_TEST_TOOLS=false
COPY prism ./prism
COPY sourcing ./sourcing
RUN if [ "$PRISM_INCLUDE_TEST_TOOLS" != "true" ]; then \
      rm -f prism/testing_ui.py prism/test_correspondence.py sourcing/simulation.py; \
    fi

FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 PLAYWRIGHT_BROWSERS_PATH=/opt/browsers \
    PRISM_ENV=cloud PRISM_RUNTIME_DIR=/tmp/prism PRISM_IMPORT_LEGACY=false
WORKDIR /app
COPY requirements.txt ./
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && pip install -r requirements.txt \
    && python -m playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 prism \
    && chmod -R a+rX /opt/browsers
COPY --chown=prism:prism .streamlit/config.toml .streamlit/config.toml
COPY --from=application_source --chown=prism:prism /source/prism ./prism
COPY --from=application_source --chown=prism:prism /source/sourcing ./sourcing
COPY --chown=prism:prism outreach ./outreach
COPY --chown=prism:prism assets ./assets
COPY --chown=prism:prism build_assets.py ./
RUN python build_assets.py
COPY --chown=prism:prism streamlit_app.py ./
USER prism
EXPOSE 8080
CMD ["python", "-m", "prism.serve"]
