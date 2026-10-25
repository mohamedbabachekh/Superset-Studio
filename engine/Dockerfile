# SharpSight AI BI — the service.
#
# No transformation tool is in it: in v1 the QoE mart is plain SQL, built at bootstrap (ADR 0027).
#
# What is in it and why:
#   git                       version control for BI projects (no remote)
#   Playwright + Chromium     the dashboard is LOOKED at: Superset 6.1's image has no browser, so its own
#                             screenshot endpoints cannot work in this kit. Headless shell only, no full browser
#   sqlglot                   the policy engine reads SQL as a tree, not as text
#
# Nothing here phones home.
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/browsers \
    DO_NOT_TRACK=1

RUN apt-get update && apt-get install -y --no-install-recommends git curl && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && pip freeze > /app-requirements.lock

# The browser and the system libraries it needs, in one layer. --only-shell: the headless shell is a third of
# the size of the full browser and is all a screenshot needs.
RUN playwright install --with-deps --only-shell chromium && rm -rf /var/lib/apt/lists/* && chmod -R a+rX /opt/browsers

# uid 1000, like the kit's Superset. The state directory exists in the image WITH that owner, so the named volume
# mounted over it is created owned by it rather than by root.
RUN useradd --uid 1000 --create-home aibi && \
    mkdir -p /app /var/lib/ai-bi /app/exports && \
    mv /app-requirements.lock /app/requirements.lock && \
    chown -R aibi:aibi /app /var/lib/ai-bi

WORKDIR /app
COPY --chown=aibi:aibi aibi/ /app/aibi/
COPY --chown=aibi:aibi tests/ /app/tests/
COPY --chown=aibi:aibi pytest.ini /app/pytest.ini
# The SQL that builds the warehouse and the QoE mart: aibi-db-init runs it from its own mount, and the tests
# here read it, so the build the suites check is the one bootstrap runs, not a copy of it.
COPY --chown=aibi:aibi sql/ /app/sql/

USER aibi
EXPOSE 8080
CMD ["uvicorn", "aibi.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
