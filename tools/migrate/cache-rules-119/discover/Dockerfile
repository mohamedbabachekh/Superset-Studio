# devkit-discover: a headless Chromium that opens new dashboards once, so the 07:00 run refills them too
# (devkit_discover.py says why). .119 has no internet: the build context is an offline bundle fetched elsewhere —
#   wheels/  playwright 1.49.1 + greenlet, pyee, typing_extensions (manylinux x86_64, cp310)
#   chromium-headless-shell-linux.zip  Playwright's Chromium 131 headless shell, revision 1148
#   debs/    the 23 Debian 12 packages the kit's image lacks for it (X11, ATK, GBM… ; found with ldd)
# and the image builds FROM the kit's own, already on the machine (Python 3.10, redis, requests).
#   docker build -t devkit-discover:1.0.0 <bundle dir>
FROM sharpsight-superset-devkit:1.0.0
USER root
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright PYTHONUNBUFFERED=1
COPY debs/ /tmp/debs/
COPY wheels/ /tmp/wheels/
COPY chromium-headless-shell-linux.zip /tmp/chs.zip
RUN dpkg -i /tmp/debs/*.deb \
 && pip install --no-cache-dir --no-index --find-links /tmp/wheels --target /app/.venv/lib/python3.10/site-packages playwright==1.49.1 \
 && mkdir -p /ms-playwright/chromium_headless_shell-1148 \
 && python -c "import zipfile; zipfile.ZipFile('/tmp/chs.zip').extractall('/ms-playwright/chromium_headless_shell-1148')" \
 && chmod +x /ms-playwright/chromium_headless_shell-1148/chrome-linux/headless_shell \
 && touch /ms-playwright/chromium_headless_shell-1148/INSTALLATION_COMPLETE \
 && rm -rf /tmp/debs /tmp/wheels /tmp/chs.zip
USER superset
ENTRYPOINT ["python", "/app/pythonpath/devkit_discover.py"]
