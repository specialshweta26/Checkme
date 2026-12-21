# The per-user computer the Lumio server runner starts (docs/SERVER_RUNNER.md).
# Headless Linux with Python, Node, git and Playwright Chromium already installed, so the browser daemon starts
# fast. Home is /home/daytona, the path the API's computer tools use on every backend.
FROM mcr.microsoft.com/playwright/python:v1.49.1-noble

ENV DEBIAN_FRONTEND=noninteractive \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PIP_BREAK_SYSTEM_PACKAGES=1 \
    LANG=C.UTF-8

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      curl ca-certificates git jq unzip zip xz-utils file less procps \
      nodejs npm sqlite3 fonts-dejavu fonts-liberation fonts-noto-color-emoji \
 && rm -rf /var/lib/apt/lists/*

RUN python3 -m pip install --no-cache-dir \
      playwright==1.49.1 requests httpx beautifulsoup4 lxml pandas numpy openpyxl xlsxwriter matplotlib \
      python-docx python-pptx pypdf reportlab pillow tabulate

# A normal user; its home becomes the per-user volume (Docker copies this folder into a new volume, keeping owner).
RUN useradd -m -d /home/daytona -s /bin/bash -u 1500 daytona \
 && mkdir -p /home/daytona/.checkme/browser /home/daytona/.npm-global /home/daytona/.local \
 && printf 'export PATH="$HOME/.npm-global/bin:$HOME/.local/bin:$PATH"\nexport NPM_CONFIG_PREFIX="$HOME/.npm-global"\n' >> /home/daytona/.profile \
 && chown -R daytona:daytona /home/daytona

USER daytona
WORKDIR /home/daytona
CMD ["sleep", "infinity"]
