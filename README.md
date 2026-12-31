# APS Usage — Home Assistant Integration

[![Release](https://img.shields.io/github/v/release/bob-laz/ha-aps-usage)](https://github.com/bob-laz/ha-aps-usage/releases/latest)
[![Validate](https://github.com/bob-laz/ha-aps-usage/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/bob-laz/ha-aps-usage/actions/workflows/validate.yml)
[![Home Assistant Marketplace](https://img.shields.io/badge/HA%20Marketplace-custom%20repository-41BDF5.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=bob-laz&repository=ha-aps-usage&category=integration)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A custom Home Assistant integration for **Arizona Public Service (APS)** customers that provides energy usage and billing sensors — no APS mobile app or CSV download required.

This is an independently maintained fork of
[Conexo-Casa/aps-csv-ha](https://github.com/Conexo-Casa/aps-csv-ha), the original
integration by [Conexo Casa](https://github.com/Conexo-Casa). It has changed too much
to merge back, so please report problems with this version here and not to the
original project.

## What You Can Do With It

- See each hour's APS usage in the [Energy dashboard](#energy-dashboard), without a
  monitor in your electrical panel.
- Follow the bill as it builds up: charges so far, average cost per day, and the demand
  peak that sets the demand charge.
- Get a [notification when APS reports an outage](#outage-notification), or before a bill
  is due.
- Check whether another APS rate plan would have cost less.

It is not suited to reacting to usage as it happens. See [Known limitations](#known-limitations).

---

## Sensors

One **APS Usage** service device groups the entities for each configured entry.
Entity IDs follow the entity names with the device name in front, such as
`sensor.aps_usage_last_meter_read_date`.

Home Assistant keeps existing entity IDs when an integration updates. To get
the IDs below on an older install, delete the APS Usage entry and add it again,
then update any dashboards, automations and templates that use the old IDs.
The new entities start without the old ones' history.

| Sensor | Entity ID | Unit | Description |
|--------|-----------|------|-------------|
| Yesterday usage | `sensor.aps_usage_yesterday_usage` | kWh | Prior day's total electricity usage |
| Yesterday on-peak usage | `sensor.aps_usage_yesterday_on_peak_usage` | kWh | Prior day's on-peak (4–7 PM weekdays) usage |
| Yesterday off-peak usage | `sensor.aps_usage_yesterday_off_peak_usage` | kWh | Prior day's off-peak usage |
| Current cycle usage | `sensor.aps_usage_current_cycle_usage` | kWh | Total kWh since current billing cycle started, including today's hours so far |
| Last 30 days usage | `sensor.aps_usage_last_30_days_usage` | kWh | Total of the last 30 complete days that APS has posted, without today |
| Current balance | `sensor.aps_usage_current_balance` | USD | Outstanding bill amount |
| Bill due date | `sensor.aps_usage_bill_due_date` | date | Next payment due date |
| Last payment amount | `sensor.aps_usage_last_payment_amount` | USD | Most recent payment amount |

The integration polls APS hourly. Daily readings can be incomplete or revised.

### Billing dates and demand

- **Last meter read date** (`sensor.aps_usage_last_meter_read_date`) reports the
  latest posted meter-read boundary for the active service agreement and
  service point. No yearly schedule or fixed day of the month is needed.
  This date can arrive after the read. APS did not supply the next scheduled
  read in the responses tested.
- **Last bill date** and **Last bill length** describe the
  latest account statement. The integration requires a unique active service
  match and rejects future dates. A bill can be issued up to 14 days after the
  meter read. For a single service, a longer gap means the posted read is out
  of date, so the boundary is unknown. Account-wide amounts can cover multiple
  services.
- **Current cycle usage** includes reported daily usage from the
  confirmed boundary date onward. This is an estimate at daily resolution.
  All usage totals include the hours APS estimated, as the APS website does.
  The precise meter-read hour and a pending bill can affect reconciliation.
  A missing boundary or a boundary before the available history produces
  `unknown`. The chart's `billCycleDates` may include unrelated dates.
- **Current cycle peak demand** (kW), **peak date** and **peak demand charge**
  (USD) use the highest on-peak demand in completed APS daily records since
  that boundary. The charge comes from the same row. Ties use the first date.
  These figures can lag live meter readings. A posted date change automatically
  recalculates the cycle from the fetched daily history.
- **Current cycle peak time** is the start of the hour of that peak. APS reports it
  separately, so it is only shown when both agree on the date. Otherwise it is
  unknown.

- **Current cycle charges so far** is what APS says this billing cycle has cost through
  yesterday, with taxes and fees. It is not a forecast of the final bill. It starts
  again with each cycle, and can go down when APS revises readings. **Current cycle
  average cost per day** is that amount divided by the days so far. Both are unknown
  when APS has no estimate, for example at the start of a cycle.
- **Bill usage change from a year ago** and **Bill charges change from a year ago**
  compare the last bill with the one whose meter read is closest to a year earlier.
  A negative value means less than a year ago. The two bills can cover a different
  number of days or another rate plan. Both are unknown until there is a bill from a
  year ago. They cover this service, while **Last bill charges** covers the whole
  account. **Last bill usage** is the kWh of the last bill.

- **Lowest-cost rate plan** is the plan on which your past bills would have cost the
  least, from APS's own comparison. **Lowest-cost rate plan savings** is how much less
  that is in total, over all bills APS compared. If you already have that plan, it is
  0. Past usage does not show how your use would change on another plan.

For automations, save the last processed boundary in a persistent helper.
Only advance it on a valid, later date. When a bill arrives several days late,
replay local demand readings since the new boundary before updating the peak.
Blindly clearing a live tracker at statement arrival can discard an early peak.

### Outages

- **Power outage** (`binary_sensor.aps_usage_power_outage`) shows whether APS reports an
  outage at your address, checked once per hour, so it can be up to an hour late.
  What APS answers during an outage has not been seen yet. Any answer that is not clear
  makes this sensor unknown.
- **Last power outage** is when the last finished outage began, and **Last power outage
  duration** how long it lasted. Both are unknown if APS has no past outage.

### Other entities

| Group | Readings |
| --- | --- |
| Daily usage | Yesterday’s super off-peak kWh, on-peak demand and demand charge, average temperature, estimated kWh in total and by period, estimated/missing flags, latest usage date, rate plan |
| Statement | Year-ago bill usage and charges, billing days, read type, average temperature, beginning and ending balances, payments, adjustments, corrections, current charges, ready and past-due flags |
| Payments | New charges, last payment date, late charge date, AutoPay enrollment, withdrawal date and amount, budget billing enrollment |
| Service | Service start and rate plan effective date |
| Optional (disabled by default) | Overnight usage, estimated overnight usage, energy charge, estimated energy charge |

AutoPay, budget billing, online bill, payment status, power outage, and estimated or missing
readings show worded states. The outage, payment status and missing readings entities have
the `problem` device class. Automations use `on` and `off` for all of them. APS does not
document what its "ready to view" flag means, so **Online bill** can read "Not ready"
after a bill has been issued.

The estimated kWh sensors are unknown on days without estimated readings. Do not add them
to **Yesterday usage**, which already includes them.

Use the device's entity list to enable optional fields when APS supplies them.
Blank values remain unknown, with one exception: after a weekend or an APS holiday,
yesterday's on-peak usage, super off-peak usage, on-peak demand and demand charge
read 0, because those periods do not exist on off-peak days. Zero is a reading,
except for average temperatures, where APS sends 0 when it has no value. Yesterday uses the previous
Arizona calendar date, including on holidays. Monetary values are in USD.
Daily charge fields may be empty for the entire plan. Cycle demand charges
are estimates and should not be summed across days.

---

## Requirements

- Home Assistant **2026.9** or newer
- An active **APS.com account** (aps.com login credentials)
- Nothing extra to install: the `cryptography` package it uses ships with Home Assistant

---

## Installation

### Marketplace (Home Assistant 2026.11 and newer)

[![Open your Home Assistant instance and show this repository in the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=bob-laz&repository=ha-aps-usage&category=integration)

Or by hand:

1. Go to **Settings → Marketplace**.
2. Select **Add from link** (top right) and enter `bob-laz/ha-aps-usage`.
   The first time, Home Assistant asks you to connect GitHub. That is a one-time,
   read-only sign-in on github.com.
3. Open **APS Usage** and select **Install**. The setup screen opens right away; a first
   install doesn't need a restart.

Updates show up under **Settings → Updates**. After an update, Home Assistant shows a
repair that offers to restart.

### HACS (Home Assistant 2026.10 and older)

1. HACS → **Integrations** → **⋮** → **Custom repositories**.
2. Add `https://github.com/bob-laz/ha-aps-usage`, category **Integration**.
3. Download **APS Usage**, then restart Home Assistant.

An existing HACS install moves to the Marketplace by itself when you upgrade to 2026.11.

### Switching from the original integration

Both versions use the same `aps_usage` domain, so only one can be installed.

1. Delete the APS Usage entry under **Settings → Devices & Services**. This removes
   its entities, and the new ones have different IDs and start without their history.
2. Uninstall `Conexo-Casa/aps-csv-ha` in the Marketplace or HACS and remove it from
   the custom repositories.
3. Install this fork as above, restart Home Assistant, and add APS Usage again.

### Manual installation

1. Download [`aps_usage.zip`](https://github.com/bob-laz/ha-aps-usage/releases/latest/download/aps_usage.zip) from the latest release.
2. Create the folder `custom_components/aps_usage/` in your Home Assistant config directory and unzip the file into it:
   ```
   config/
   └── custom_components/
       └── aps_usage/   (all files)
   ```
3. **Restart Home Assistant.**
4. Follow [Configuration](#configuration) below.

> **Tip:** If you have SSH or terminal access to your HA host, you can install from there:
> ```bash
> curl -fL -o /tmp/aps_usage.zip \
>   https://github.com/bob-laz/ha-aps-usage/releases/latest/download/aps_usage.zip
> mkdir -p /config/custom_components/aps_usage
> unzip -o /tmp/aps_usage.zip -d /config/custom_components/aps_usage
> ```
> Then restart HA.

---

## Configuration

1. Go to **Settings → Devices & Services → Add Integration**.
2. Search for **APS Usage** and click it.
3. Enter your **APS.com username** and **password** (the same credentials you use at [aps.com](https://www.aps.com) or the APS mobile app).
4. Click **Submit**.

The integration will authenticate, auto-detect your active service agreement, and create all sensors. No account ID or meter number is needed — these are discovered automatically from your account.

Each APS account can be added once.

To use several APS logins, add the integration once for each. Every login gets its own device, entities and hourly history. Each device is called **APS Usage**, so give it another name, such as "APS Cabin", when Home Assistant asks after setup. You can also rename it later.

To change the username or password later, open **⋮** next to the account and choose **Reconfigure**. Your entities and history are kept. The new login must belong to the same APS account.

If you delete an account and add it again within 30 days, Home Assistant restores the same entities with your names and settings.

> **Multiple service addresses:** If you have more than one APS service address under a single account, the integration automatically selects the **currently active** service (the one with no end date). All sensors reflect that address. The `premise_address` attribute on each sensor shows which address is being used.

---

## Hourly Usage History

The integration also imports APS's hourly readings into Home Assistant's
long-term statistics, stored under the hour the energy was used. They are
statistics, not entities: find them by name in a statistics graph card or in the
Energy dashboard's statistic picker. Your APS username follows each name in brackets.

- APS hourly usage
- APS hourly on-peak usage
- APS hourly off-peak usage
- APS hourly super off-peak usage

A period your plan never reports is left out. The first import covers 30 days and
makes one request per day of usage. After that, new days are added as APS posts
them. A day is read again when APS changes its daily total: any change in the last
three days, and up to 60 days back when the stored hours differ from the total by more
than 0.2 kWh or 0.5%, whichever is larger.
Hours missing from a partial day are stored as 0 until APS fills them in.

One more request adds older hours to **APS hourly usage**, up to a year back but not
from before your service began. This happens once, also for an existing install, and
moves the stored sums up without changing any hour's usage. The older hours:

- have no on-peak and off-peak split, so the other three statistics start later
- can include hours that APS estimated, which it does not mark here
- are about 0.1 to 0.3% higher than the daily totals, because APS rounds them less
- are left out, not stored as 0, where APS has none

If that request fails, it is tried again a day later or after a restart.

## Energy Dashboard

Add **APS hourly usage** as grid consumption in the Energy dashboard's settings. It puts
each hour's usage where it belongs, up to a year back. APS posts usage about a day late,
so today stays empty.

To see the periods separately, add the on-peak, off-peak and super off-peak statistics
instead. Use either the total or the separate periods, and do not add them next to
another meter that measures the same usage: it would be counted twice.

The sensors are a poorer fit. Only **Current cycle usage** can be picked there, and it
counts a whole day's usage at the time APS posts it. The other kWh sensors are snapshots,
such as yesterday's total, so they have no state class and can't be added.

---

## Sensor Attributes

### Energy Sensors (kWh)
All energy sensors carry these extra attributes:

| Attribute | Example | Description |
|-----------|---------|-------------|
| `account_id` | `1234567890` | APS account number |
| `premise_address` | `123 E EXAMPLE ST...` | Service address |
| `latest_data_date` | `2026-05-13` | Last complete day with usage, never today |
| `bill_cycle_start` | `2026-04-09` | Start of current billing cycle |

`sensor.aps_usage_current_cycle_usage` also includes:

| Attribute | Example | Description |
|-----------|---------|-------------|
| `bill_cycle_dates` | `["2026-03-10", "2026-04-09"]` | Diagnostic dates in APS response order. May include non-billing markers. |
| `rate_plan` | `R3-47` | APS rate plan code |

### Balance Sensor (`sensor.aps_usage_current_balance`)

| Attribute | Example | Description |
|-----------|---------|-------------|
| `due_date` | `06-01-2026` | Payment due date |
| `new_charges` | `0` | New charges this period |
| `auto_pay` | `true` | AutoPay enrolled |
| `budget_billing` | `true` | Budget Billing enrolled |
| `last_payment_amount` | `303.52` | Most recent payment |
| `last_payment_date` | `04-30-2026` | Date of last payment |

### Last Payment Sensor (`sensor.aps_usage_last_payment_amount`)

| Attribute | Example | Description |
|-----------|---------|-------------|
| `last_payment_date` | `04-30-2026` | Date of last payment |
| `account_id` | `1234567890` | APS account number |

---

## Dashboard Examples

These use only cards that come with Home Assistant. To add one, edit your dashboard,
choose **Add card**, then **Manual**, and paste the YAML.

The examples use the default entity IDs. If your APS Usage device is in an area, your IDs
may start with its name, such as `sensor.garage_aps_usage_current_balance`. Change them in
the YAML, or pick the entities again in the card editor.

### Usage and billing

```yaml
type: grid
title: APS
columns: 2
square: false
cards:
  - type: tile
    entity: sensor.aps_usage_current_cycle_usage
    name: This cycle
  - type: tile
    entity: sensor.aps_usage_yesterday_usage
    name: Yesterday
  - type: tile
    entity: sensor.aps_usage_current_cycle_charges_so_far
    name: Charges so far
    icon: mdi:cash-clock
  - type: tile
    entity: sensor.aps_usage_current_cycle_average_cost_per_day
    name: Cost per day
    icon: mdi:chart-line
  - type: tile
    entity: sensor.aps_usage_current_balance
    name: Balance
  - type: tile
    entity: sensor.aps_usage_bill_due_date
    name: Due date
  - type: tile
    entity: sensor.aps_usage_current_cycle_peak_demand
    name: Peak demand
  - type: tile
    entity: binary_sensor.aps_usage_power_outage
    name: Power outage
    icon: mdi:transmission-tower
```

**Charges so far** covers the current billing cycle. **Balance** is what you owe on bills
APS has already issued. Peak demand matters only on plans with a demand charge, so remove
that tile if yours has none.

### Hourly usage chart

The [hourly statistics](#hourly-usage-history) have IDs that differ for every account.
To find yours, open **Settings → Tools → Statistics** (**Developer tools → Statistics** in
older versions) and search for `aps_usage:`. Replace `YOUR_ID` below with the part
between `aps_usage:` and the period.

```yaml
type: statistics-graph
title: APS hourly usage
chart_type: bar-stack
period: hour
days_to_show: 4
stat_types:
  - change
entities:
  - entity: aps_usage:YOUR_ID_off_peak
    name: Off-peak
    color: "#4c8bf5"
  - entity: aps_usage:YOUR_ID_super_off_peak
    name: Super off-peak
    color: "#2fa58a"
  - entity: aps_usage:YOUR_ID_on_peak
    name: On-peak
    color: "#f28c28"
```

Remove the periods your plan doesn't have. For one color, or to look back further than
the split goes, use only `aps_usage:YOUR_ID_usage`.

### Outage notification

This is an automation, not a card. Create an empty one, choose **Edit in YAML** from its
menu, and put your own phone in the last step.

```yaml
alias: APS power outage
triggers:
  - trigger: state
    entity_id: binary_sensor.aps_usage_power_outage
    to: "on"
actions:
  - action: notify.mobile_app_YOUR_PHONE
    data:
      title: Power outage
      message: APS reports an outage at your address.
```

The integration checks once per hour, so the notification can be up to an hour late. It
is sent only if Home Assistant and your internet connection still have power, for example
from a battery backup. If the sensor drops out during an outage, for example when Home
Assistant restarts, you get the notification again.

---

## Update Frequency

The integration polls APS **once per hour**. APS updates usage data daily (not real-time), so energy readings reflect usage through the **previous day**. Balance and billing data reflects your current APS.com account balance at the time of the last poll.

| Read | Data |
| --- | --- |
| Every hour | Daily usage, balance and latest bill, charges so far this cycle, current outage |
| About once a day | Past bills, rate plan comparison, time of the demand peak, last outage |
| When APS posts or changes a day | Hourly history of that day |
| Once | Older hourly history |

The daily ones are also read when something they depend on changes, such as a new bill,
and again about six hours after a failure. If charges so far, an outage or one of the
daily requests fails, only its own sensors are affected. Usage and billing still update.

After a restart, usage and billing appear first. The past bills, comparisons, charges so
far and outage sensors show unknown until APS has answered, about 10 seconds later.

---

## Known Limitations

- **Not live:** APS posts usage about a day late and can revise recent days.
- **One service address per APS account:** the active one. Others can't be chosen.
- **Older hours have no on-peak split:** APS gives only the total for the hours before the
  first 30 days.
- **No solar data:** solar generation and energy sent to the grid are not shown, and accounts
  with solar are untested, because the maintainer doesn't have one. If you do and would like
  to help add it, please [open an issue](https://github.com/bob-laz/ha-aps-usage/issues).
- **Read-only:** you can't pay a bill, change your rate plan or report an outage.
- **Unofficial:** APS offers no public API, so a change at APS can stop updates until the
  integration is updated.

---

## Removing the Integration

1. Go to **Settings → Devices & Services → APS Usage**.
2. Open the **⋮** menu next to your account and select **Delete**. This removes its device and entities, and the saved APS login.
3. To remove the files too, uninstall **APS Usage** in the Marketplace or HACS (or delete `config/custom_components/aps_usage/` after a manual install), then restart Home Assistant.

The imported hourly history stays in Home Assistant's database. To delete it, open **Settings → Tools → Statistics** (**Developer tools → Statistics** in older versions), select the statistics whose IDs start with `aps_usage:`, and choose **Delete selected statistics**. This can't be undone.

If you used these statistics in the Energy dashboard, remove them there as well.

---

## Troubleshooting

### "Invalid username or password" during setup
- Verify your credentials work at [aps.com](https://www.aps.com/en/Authorization/Login).
- Enter the username you use to sign in there, not your account number.

### "Could not sign in to APS right now" during setup
APS could not be reached or is limiting sign-ins. Wait 5–10 minutes and try again.

### After changing your APS password
When APS rejects the saved password, the integration stops updating, so that repeated attempts cannot lock your account. Home Assistant then asks you to sign in again: open **Settings → Devices & Services → APS Usage** and enter the new password. Your entities and history are kept.

### Integration in "Setup Retry" / sensors unavailable
Home Assistant retries by itself: during setup after a short wait, later at the next hourly update. The error is shown on the integration's page and in **Settings → System → Logs** (search for `aps_usage`):

| Error | Cause | Fix |
|-------|-------|-----|
| `Login blocked/failed` | APS did not give a usable answer to the sign-in. Often it is limiting sign-ins, but it can also have problems or have changed its login | Wait; reloading again and again can make it worse. If it lasts more than a day, [open an issue](https://github.com/bob-laz/ha-aps-usage/issues) with your [diagnostics file](#download-diagnostics) |
| `No active service agreement found` or `no service agreement` | The account has no service agreement the integration can use | Open an issue with your diagnostics file |
| Other `APS authentication error` | The sign-in failed or APS changed its response | If it lasts more than a day, open an issue with your diagnostics file |
| `APS connection error` | Home Assistant can't reach APS | Check its network and DNS |
| `APS unexpected error` | The text after it says more. `Failed to reach the APS API` or `TimeoutError` means a network problem or a slow answer from APS. Anything else can be a problem at APS, a changed response or a bug in the integration | For a network problem, check Home Assistant's network and DNS. If it lasts more than a day, open an issue with your diagnostics file |

### Download diagnostics
Open **Settings → Devices & Services → APS Usage**, then **⋮** next to your account, and
choose **Download diagnostics**. Attach the file when you report a problem. It also works
while the integration is in "Setup Retry".

It shows which requests to APS worked and when, how recent the data is, and which values
are missing. `getactiveincidents` normally shows result 400, because APS answers that way
when there is no current outage. The file has only the status, not what APS wrote.

The file leaves out your username, password, sign-in tokens, account and meter numbers,
address, usage and amounts. Home Assistant adds its version, your time zone and a list of
your custom integrations.

### Enable debug logging
1. Open **Settings → Devices & Services → APS Usage**, then **⋮** at the top, and choose
   **Enable debug logging**.
2. Reload your account from the **⋮** menu next to it, or wait for the next hourly update.
3. Choose **Disable debug logging** in the same place. Your browser downloads the log.

To log from the start of Home Assistant, set `custom_components.aps_usage: debug` under
[`logger`](https://www.home-assistant.io/integrations/logger/) in `configuration.yaml`
instead. Remove account numbers from a log before you share it.

---

## How It Works

This integration was reverse-engineered from the APS website (`aps.com`) and the Android mobile app (`com.aps.apsconsumerapp` v4.0.10, decompiled with jadx + hermes-dec).

### Authentication Flow
1. **Password encryption:** The password is encrypted with an RSA-2048 public key using PKCS#1 v1.5 (replicating the `JSEncrypt` library used by the APS website login form, key extracted from `aps-apscom.js`).
2. **Login:** `POST https://www.aps.com/api/sitecore/SitecoreReactApi/UserAuthentication` — returns `{isLoginSuccess: true, redirectUrl: "..."}`.
3. **Session establishment:** `GET {redirectUrl}` — establishes ASP.NET session cookies.
4. **Token retrieval:** `GET https://www.aps.com/api/sitecore/sitecorereactapi/GetAllUserDetails` — returns the Azure AD B2C access token (`B2C_AccessToken`), account details, and `getSASPListByAccountID` containing all service agreements with meter numbers.
5. **Renewal:** the token lasts one hour. The integration then exchanges the refresh token APS supplied for a new one at APS's login service, `apsprodb2c.b2clogin.com`, and reads billing from `mobi.aps.com` with it. It signs in again only if that fails. Tokens are kept in memory only.

### Usage Data
- Endpoint discovered in `Accounts/Dashboard.js` (loaded by the APS account dashboard page):
  ```
  GET https://mobi.aps.com/ccb-billing/v1/getdailyusagecharges
  ```
  Query parameters: `action=read`, `accountNumber`, `userName`, `emailAddress`, `sAID` (Service Agreement ID), `spId` (Service Point ID), `startDate`, `endDate`, `cSSUser=APSCOM`

- The **active service agreement** is identified from `getSASPListByAccountID` as the entry with an agreement ID and an empty `sAEndDate` field. Solar production meters have no agreement ID and are skipped.

- The response contains a `series` array (one entry per day) with `totalUsage`, `onPeakUsage`, `offPeakUsage`, temperature, and charge amounts, plus `billCycleDates` (unverified chart markers).

- Each update asks for the last 60 days. If APS times out (HTTP 408), it is asked once more for 30. Totals that need the missing days are then unknown, and hourly usage is only added if no day would be left out.

- Hourly readings come from `gethourlyusagecharges` on the same host, which takes a single `date`. Older ones come from `customeraccountservices/v1/getsimpleusagedata`, one request for up to 365 days of total usage.

### Financial Data
- These requests, all on `mobi.aps.com`, only read data, also where they use POST: `getestimatedcharges`, `getbilledusagehistory`, `billandbudgetinfo`, `getresidentialratecompare`, `getbilledpeakdemandsbydates`, `getactiveincidents` and `getarchivedincidents`.
- Extracted from the `GetAllUserDetails` response, or from `customeraccountservices/v1/GetAccountDetailsDashboard` on `mobi.aps.com` after a token refresh. In both, `getAccountFinancialDetails` contains `currentBalance`, `dueDt`, `lastPayAmt`, `lastPayDt`, and `newCharges`.

---

## Privacy & Security

- Credentials are stored in **Home Assistant's config entry storage**. They are never logged or transmitted to any third party.
- All network requests go directly to `www.aps.com`, `mobi.aps.com` and the Azure AD B2C login service APS uses.
- The integration is **read-only** — it makes no changes to your APS account.
- The integration uses `cryptography` (included with Home Assistant) for RSA password encryption.

---

## Testing

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run
`scripts/check`. It runs the linter, the formatting check and all tests on the oldest
supported and the latest Home Assistant, the same way as the checks on pull requests.
`scripts/check fix` applies formatting, and `scripts/check help` lists the single checks.

The tests use made-up responses and need no APS login. They include one against a real
Home Assistant registry and one against a temporary recorder database.

## Contributing

Pull requests are welcome! Please run `scripts/check` first. When reporting a bug, please include:
1. Your Home Assistant version (`Settings → About`)
2. The integration version
3. The [diagnostics file](#download-diagnostics)
4. Relevant log entries (with **all credentials and account numbers redacted**)

## Credits

[Conexo Casa](https://github.com/Conexo-Casa) created the
[original integration](https://github.com/Conexo-Casa/aps-csv-ha), including the APS
sign-in, the usage and billing requests and the first sensors. This fork builds on
that work under the same MIT license.

The hourly import builds on work by
[anuroopranghat](https://github.com/anuroopranghat/aps-csv-ha) and
[damianharouff](https://github.com/damianharouff/aps-csv-ha).

---

## License

[MIT License](LICENSE)

---

## Disclaimer

This integration is not affiliated with, endorsed by, or supported by Arizona Public Service Company (APS). It uses undocumented private APIs that APS may change at any time. Use at your own risk.

The APS name and logo are trademarks of their owner. They are used only to identify the service, and the MIT License does not cover them.
