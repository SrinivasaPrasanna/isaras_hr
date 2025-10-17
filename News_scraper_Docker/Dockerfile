# syntax=docker/dockerfile:1
FROM python:3.11-slim

# System libs for lxml; tzdata helps pandas/timezones
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential libxml2 libxslt1.1 libxml2-dev libxslt1-dev tzdata \
 && rm -rf /var/lib/apt/lists/*

# Safer non-root user
RUN useradd -ms /bin/bash appuser
WORKDIR /app

# Install deps first (cache-friendly)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Handle spaces in filename (copy to a normalized name inside the image)
COPY ["news scraper.py", "/app/news_scraper.py"]

# Output folder + permissions
RUN mkdir -p /app/output && chown -R appuser:appuser /app
USER appuser

# Default: scrape IndianExpress for today (adjust your script’s defaults)
CMD ["python", "/app/news_scraper.py"]
