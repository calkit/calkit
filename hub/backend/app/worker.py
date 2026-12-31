"""What ``rq worker`` loads as its config before it runs any jobs, so theirs
and its own logs look like the API's.
"""

from app.core import configure_logging

configure_logging()
