// Trigger script of the `needs-you-mail-reader` cron row (scripts/cron/manifest.yaml),
// docs/runbook.md "The mail reader's inbox query". It fires on every run and appends
// the run's inbox query, which the prompt has the model copy: left to choose from its
// reading of the clock, the model searched the evening's 8 hours on 15 of 47 runs at 08:45
// (1 November to 26 December 2026), so the night's mail never reached the morning digest.
// Before 12:00 Europe/Dublin it is 16 hours, the mail since the 16:45 run; after, 8 hours.
// OpenClaw runs trigger scripts in QuickJS, which has no Intl and keeps local time at UTC,
// so Dublin's offset is the EU summer-time rule: UTC+1 from 01:00 UTC on the last Sunday
// of March to 01:00 UTC on the last Sunday of October.
const lastSundayAt0100Utc = (year, month) => {
  const lastDay = new Date(Date.UTC(year, month + 1, 0));
  return Date.UTC(year, month, lastDay.getUTCDate() - lastDay.getUTCDay(), 1);
};
const now = Date.now();
const year = new Date(now).getUTCFullYear();
const summer = now >= lastSundayAt0100Utc(year, 2) && now < lastSundayAt0100Utc(year, 9);
const dublinHour = new Date(now + (summer ? 3600000 : 0)).getUTCHours();
const hours = dublinHour < 12 ? 16 : 8;
return { fire: true, message: `Inbox query for this run: 'in:inbox newer_than:${hours}h'` };
