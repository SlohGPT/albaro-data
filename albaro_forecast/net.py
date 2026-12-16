"""Plain HTTP with retries and a byte counter. Standard library only."""
import threading, time, urllib.error, urllib.request

UA = "albaro-forecast/1.0 (+https://github.com/SlohGPT/albaro-data)"
_lock = threading.Lock()
BYTES = {"n": 0, "requests": 0}


def get(url, rng=None, timeout=90, tries=4, allow_404=False):
    """GET (optionally a byte range). Returns bytes, or None for a 404 when allow_404."""
    headers = {"User-Agent": UA}
    if rng:
        headers["Range"] = "bytes=%d-%d" % rng
    err = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
                data = r.read()
            with _lock:
                BYTES["n"] += len(data)
                BYTES["requests"] += 1
            return data
        except urllib.error.HTTPError as e:
            if e.code == 404 and allow_404:
                return None
            err = e
        except Exception as e:  # network hiccup
            err = e
        time.sleep(1.5 * (i + 1))
    raise err
