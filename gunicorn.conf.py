"""Gunicorn settings picked up automatically from the working directory.

systemd starts gunicorn without ``-c``, and gunicorn then loads
``./gunicorn.conf.py`` from its working directory — which is this repository —
so these settings reach production without editing the (root-owned) unit file.

Deliberately narrow: **only** ``worker_class`` and ``threads`` are set here.
The unit file owns ``bind``, ``workers``, logging and ``chdir``; leaving them
untouched means this file cannot misconfigure them, whatever the loading order
between file and command line happens to be. Remove this file and restart to
revert (``rm gunicorn.conf.py && sudo systemctl restart novia-bot``).

Why gthread
-----------
Three *sync* workers answer three requests at a time: while one user's PDF is
being processed the other two wait, which is what "the bot is slow" feels like
from the outside. ``gthread`` keeps the same three workers but gives each a
pool of four threads, so twelve requests are in flight at once and a long
download no longer blocks anybody. Gunicorn's 30 s worker timeout does not
kill a busy thread pool the way it kills a busy sync worker, so long-running
tools are also safer here.
"""

#: Sync workers were the concurrency ceiling (one request per worker).
worker_class = "gthread"

#: Threads per worker → 3 workers × 4 threads = 12 concurrent requests.
threads = 4

#: Idle keep-alive between the reverse proxy and gunicorn.
keepalive = 5
