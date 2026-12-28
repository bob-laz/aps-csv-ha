"""Constants for the APS Usage integration."""

from datetime import timedelta

DOMAIN = "aps_usage"

# Update interval: every hour (APS data refreshes daily, not real-time)
UPDATE_INTERVAL_SECONDS = 3600

# Days of daily usage history to fetch (60 gives ~2 billing cycles)
DAYS_OF_HISTORY = 60

# APS times out on long ranges, so never ask for more days of daily usage than this
MAX_DAYS_PER_REQUEST = 180

# Hourly statistics: days to import the first time, recent days to read again when
# APS revises them, and the pause between requests (one request per day of usage).
STATS_BACKFILL_DAYS = 30
STATS_RECHECK_DAYS = 3
STATS_REQUEST_DELAY_SECONDS = 1

# Older hours come from one request that covers up to this many days. It has no
# on-peak and off-peak split. A failure is tried again after the given time.
STATS_HISTORY_DAYS = 365
STATS_HISTORY_RETRY_SECONDS = 86400

# Optional data that rarely changes: how often to read it, and when to try again after
# a failure. Just below a round number, so that the hourly update does not miss it.
OPTIONAL_REFRESH = timedelta(hours=23, minutes=30)
OPTIONAL_RETRY = timedelta(hours=5, minutes=30)
