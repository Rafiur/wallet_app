# Bangla PDF decoding sidecar for the wallet app.
#
# Debian-based, not Alpine: pikepdf needs qpdf and pdfplumber pulls in a C
# extension stack, and the manylinux wheels for both assume glibc. Alpine would
# mean building qpdf from source for no benefit.
FROM python:3.12-slim

# tesseract-ocr-ben is what makes the `scanned` route useful — without the
# Bengali language data Tesseract falls back to English and returns noise.
RUN apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr \
        tesseract-ocr-ben \
        tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# The vendored decoder, its bundled reference TTFs, and the service layer.
COPY bangla_decoder/ ./bangla_decoder/
COPY app.py config.py decoder_service.py ./

# Scratch space for per-job PDFs. Mount a tmpfs over this in production:
#   docker run --tmpfs /app/_work:rw,noexec,nosuid,size=256m
# These are tax documents; they should never touch a persistent layer.
ENV TAX_PARSER_WORK_DIR=/app/_work
RUN mkdir -p /app/_work

# Run unprivileged.
RUN useradd --create-home --uid 10001 parser && chown -R parser:parser /app
USER parser

EXPOSE 8100

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8100/health').read()"

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8100"]