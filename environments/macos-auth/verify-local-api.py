#!/usr/bin/env python3
"""Read-only smoke tests for the local web/API installation."""
import argparse
import base64
import json
import time
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

UI = "http://localhost:8081"
SOLR = "http://localhost:8983/solr"


def get(url, headers=None):
    with urlopen(Request(url, headers=headers or {}), timeout=15) as response:
        if response.status != 200:
            raise ValueError(f"HTTP {response.status} for {url}")
        return response.read()


def get_json(url, headers=None):
    data = json.loads(get(url, headers))
    if not isinstance(data, dict) or data.get("error"):
        raise ValueError(f"Invalid or error JSON at {url}")
    return data


def verify(config_path):
    config = {}
    for line in config_path.read_text().splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            config[key.strip()] = value.strip()
    if config.get("SOLR_SERVER") != "172.168.0.10:8983" or config.get("PROTOCOL") != "http":
        raise ValueError("Invalid local API configuration")
    token = base64.b64encode((config["SOLR_USER"] + ":" + config["SOLR_PASS"]).encode()).decode()
    auth = {"Authorization": "Basic " + token}
    expected = get_json(SOLR + "/job/select?q=*:*&rows=0&wt=json", auth)["response"]["numFound"]
    # The HTTP request is read-only. Never print the credentials or response body.
    html = get(UI + "/")
    if not html.strip():
        raise ValueError("Empty frontend response")
    print("PASS: frontend HTTP 200", flush=True)
    get_json(UI + "/api/v1/total/")
    print("PASS: API v1 total HTTP 200, valid JSON", flush=True)
    result = get_json(UI + "/api/v1/search/?page=1&rows=4")["response"]
    docs, count = result["docs"], result["numFound"]
    if count != expected or not isinstance(docs, list) or len(docs) != min(4, expected):
        raise ValueError("API search count/page differs from local Solr")
    if any(not isinstance(doc, dict) or not doc.get("url") or "title" not in doc for doc in docs):
        raise ValueError("Unexpected job response format")
    print(f"PASS: API v1 search; {count} jobs, {len(docs)} returned", flush=True)
    if expected == 0:
        print("WARNING: source is empty; visual job rendering still needs testing", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    for attempt in range(3):
        try:
            verify(args.config)
            break
        except (HTTPError, URLError, OSError, ValueError, KeyError, TypeError) as exc:
            # Report error class/status without potentially sensitive response content.
            detail = f"HTTP {exc.code}" if isinstance(exc, HTTPError) else type(exc).__name__
            print(f"Local API smoke test failed ({detail}), attempt {attempt + 1}/3", flush=True)
            if attempt == 2:
                raise SystemExit("FAIL: local API is not ready; inspect Apache logs and API configuration")
            time.sleep(2)
