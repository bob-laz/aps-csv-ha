"""Constants for the APS Usage integration."""

DOMAIN = "aps_usage"
# Tells a second and later account apart in names. The first account has none.
CONF_LABEL = "label"

# Update interval: every hour (APS data refreshes daily, not real-time)
UPDATE_INTERVAL_SECONDS = 3600

# Days of daily usage history to fetch (60 gives ~2 billing cycles)
DAYS_OF_HISTORY = 60

# Hourly statistics: days to import the first time, recent days to read again when
# APS revises them, and the pause between requests (one request per day of usage).
STATS_BACKFILL_DAYS = 30
STATS_RECHECK_DAYS = 3
STATS_REQUEST_DELAY_SECONDS = 1
