// Money – home-screen widget for iPhone (Scriptable app, free on the App Store).
//
// Easiest: Money › Profile › Widgets › Create key, then "Copy script": the
// script comes with SITE and KEY already filled in. Paste it in Scriptable.
// By hand: set SITE and KEY below.
// Then long-press the home screen › + › Scriptable › add the widget › tap it
// while it shakes › Script: this one. Tapping the widget opens "New transaction".

const SITE = "https://money.example.com";   // your Money address
const KEY = "mk_...";                         // the key from Profile › Widgets

const req = new Request(`${SITE}/api/summary/`);
req.headers = { Authorization: `Bearer ${KEY}` };

let data;
try {
  data = await req.loadJSON();
} catch (e) {
  data = null;
}

const fmt = (v) => Number(v).toLocaleString(undefined, { maximumFractionDigits: 0 });
const w = new ListWidget();
w.backgroundColor = new Color("#157a63");
w.url = `${SITE}/add/`;
w.setPadding(14, 14, 14, 14);

function line(text, size, opacity = 1, bold = false) {
  const t = w.addText(text);
  t.font = bold ? Font.boldSystemFont(size) : Font.systemFont(size);
  t.textColor = new Color("#ffffff", opacity);
  t.minimumScaleFactor = 0.6;
  return t;
}

if (!data || data.month_spending === undefined) {
  line("Money", 14, 0.8, true);
  w.addSpacer(6);
  line("Cannot load: check the key", 12, 0.9);
} else {
  if (data.net_worth !== null) {
    line("Net worth", 11, 0.75);
    line(`${fmt(data.net_worth)} ${data.currency}`, 20, 1, true);
    w.addSpacer(8);
  }
  line("Spent this month", 11, 0.75);
  line(`${fmt(data.month_spending)} ${data.currency}`, 15, 1, true);
  w.addSpacer(4);
  for (const c of data.top_categories.slice(0, config.widgetFamily === "small" ? 1 : 3)) {
    line(`${c.icon} ${c.name} ${fmt(c.amount)}`, 11, 0.85);
  }
}

if (config.runsInWidget) {
  Script.setWidget(w);
} else {
  await w.presentSmall();
}
Script.complete();
