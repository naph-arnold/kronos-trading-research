"use client";

import { useEffect, useMemo, useState } from "react";
import { Panel, Stat, StateBadge, KindTag } from "@/components/ui";

const ZONE = "America/New_York";
type WindowInfo = { name: string; zone: string; start: Date; observeEnd: Date; end: Date };

function nyParts(date: Date) {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: ZONE, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23"
  }).formatToParts(date);
  return Object.fromEntries(parts.map(p => [p.type, p.value]));
}
function nyDateAt(date: Date, hour: number, minute = 0) {
  const p = nyParts(date);
  const target = Date.UTC(Number(p.year), Number(p.month) - 1, Number(p.day), hour, minute);
  let guess = target;
  for (let i = 0; i < 3; i++) {
    const got = nyParts(new Date(guess));
    const represented = Date.UTC(Number(got.year), Number(got.month) - 1, Number(got.day),
      Number(got.hour), Number(got.minute), Number(got.second));
    guess += target - represented;
  }
  return new Date(guess);
}
function windowsFor(date: Date): WindowInfo[] {
  const utcDay = new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate()));
  const londonStart = new Date(utcDay.getTime() + 2 * 60 * 60 * 1000);
  return [
    { name: "Tokyo", zone: ZONE, start: nyDateAt(date, 19), observeEnd: nyDateAt(date, 20), end: nyDateAt(date, 22) },
    { name: "New York", zone: ZONE, start: nyDateAt(date, 8), observeEnd: nyDateAt(date, 9), end: nyDateAt(date, 11) },
    { name: "London", zone: "UTC", start: londonStart, observeEnd: new Date(londonStart.getTime() + 60 * 60 * 1000), end: new Date(londonStart.getTime() + 180 * 60 * 1000) }
  ].sort((a,b) => a.start.getTime() - b.start.getTime());
}
function clock(ms: number) {
  const s = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return [h,m,sec].map(v => String(v).padStart(2,"0")).join(":");
}
function sessionState(now: Date) {
  const today = windowsFor(now);
  for (const w of today) {
    if (now >= w.start && now < w.observeEnd) return { label: w.name + " · observation", state: "observing", detail: "Opening range is being formed. No entries are permitted.", next: w.observeEnd, window: w };
    if (now >= w.observeEnd && now < w.end) return { label: w.name + " · execution window", state: "execution", detail: "Execution window is active, subject to all SMR-1 conditions.", next: w.end, window: w };
  }
  const next = [...today, ...windowsFor(new Date(now.getTime() + 86400000))].find(w => w.start > now);
  return { label: "Outside eligible sessions", state: "waiting", detail: "SMR-1 is inactive. It evaluates Tokyo, New York and the fixed-UTC London session.", next: next?.start ?? null, window: next ?? null };
}

export default function SMR1Page() {
  const [now, setNow] = useState<Date | null>(null);
  useEffect(() => {
    setNow(new Date());
    const id = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(id);
  }, []);
  const session = useMemo(() => now ? sessionState(now) : null, [now]);
  const fmt = (d: Date | null) => d ? new Intl.DateTimeFormat("en-US", { timeZone: session?.window?.zone ?? ZONE, hour: "2-digit", minute: "2-digit", hour12: false }).format(d) + (session?.window?.zone === "UTC" ? " UTC" : " ET") : "—";
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div><div className="text-xs uppercase tracking-[.18em] text-info">Strategy monitor · XAUUSD</div>
          <h1 className="mt-1 text-2xl font-semibold text-slate-50">SMR-1 · Liquidity Sweep & M1 MSB</h1>
          <p className="mt-1 text-sm text-mute">Tokyo + New York + London · M1 sets direction · M5 is an optional confirmation filter for Arm B</p></div>
        <div className="rounded-lg border border-line bg-ink-900 px-3 py-2 text-xs text-mute">Forward testing · paper only · no broker orders</div>
      </div>

      <Panel title="Session gate" right={<StateBadge state={session?.state ?? "unknown"} label={session?.label ?? "checking clock"} />}>
        <div className="grid gap-4 p-4 md:grid-cols-3">
          <div><div className="text-[11px] uppercase tracking-wider text-mute">New York time</div><div className="num mt-1 text-2xl text-slate-100">{now ? new Intl.DateTimeFormat("en-US", { timeZone: ZONE, hour:"2-digit", minute:"2-digit", second:"2-digit", hour12:false }).format(now) : "—"}</div><div className="text-xs text-mute">Timezone-aware · DST adjusted</div></div>
          <div><div className="text-[11px] uppercase tracking-wider text-mute">Session status</div><div className="mt-1 text-lg font-semibold text-slate-100">{session?.label ?? "Checking…"}</div><p className="mt-1 text-xs text-mute">{session?.detail}</p></div>
          <div><div className="text-[11px] uppercase tracking-wider text-mute">{session?.state === "observing" ? "Observation ends" : session?.state === "execution" ? "Execution closes" : "Next session begins"}</div><div className="num mt-1 text-2xl text-info">{now && session?.next ? clock(session.next.getTime() - now.getTime()) : "—"}</div><div className="text-xs text-mute">{fmt(session?.next ?? null)}</div></div>
        </div>
        <div className="border-t border-line px-4 py-3 text-xs text-mute">Tokyo: 19:00–22:00 ET · New York: 08:00–11:00 ET · London: 02:00–05:00 UTC (fixed UTC). Each session uses 60 minutes observation then 120 minutes execution.</div>
      </Panel>

      <div className="grid gap-4 md:grid-cols-2">
        <Panel title="Arm A · Baseline" right={<KindTag kind="simulated" />}>
          <div className="p-4"><div className="text-lg font-semibold text-slate-100">M1 MSB → M1 retest</div><p className="mt-1 text-xs text-mute">Direction is established by the first qualifying M1 body-close displacement break inside the opening range.</p>
            <ol className="mt-4 space-y-2 text-sm">{["Build ORH / ORL during first 60 minutes","Wait for first clean M1 MSB; close must be strictly inside range","Wait for M1 retest of broken level / OB-BB area","Require directional candle-close confirmation","Minimum target distance: 2.3R"].map((x,i)=><li key={i} className="flex gap-2"><span className="num text-info">{String(i+1).padStart(2,"0")}</span><span className="text-slate-300">{x}</span></li>)}</ol>
          </div>
        </Panel>
        <Panel title="Arm B · M5-filtered" right={<KindTag kind="simulated" />}>
          <div className="p-4"><div className="text-lg font-semibold text-slate-100">M1 MSB → M5 confirmation → M1 retest</div><p className="mt-1 text-xs text-mute">Same M1 direction-setting signal as Arm A. M5 only filters confirmation; it never replaces M1 MSB.</p>
            <ol className="mt-4 space-y-2 text-sm">{["Use the same qualifying M1 MSB as Arm A","Require completed M5 same-direction swing confirmation","M5 confirmation must arrive within four completed M5 bars","Then wait for the same M1 retest and candle-close confirmation","Compare outcomes against Arm A using identical market conditions"].map((x,i)=><li key={i} className="flex gap-2"><span className="num text-info">{String(i+1).padStart(2,"0")}</span><span className="text-slate-300">{x}</span></li>)}</ol>
          </div>
        </Panel>
      </div>

      <Panel title="Live setup state" right={<StateBadge state="unavailable" label="Awaiting forward feed" />}>
        <div className="grid grid-cols-2 gap-3 p-4 md:grid-cols-4">
          <Stat label="Opening range high" value="—" sub="ORH · not formed" />
          <Stat label="Opening range low" value="—" sub="ORL · not formed" />
          <Stat label="M1 MSB direction" value="—" sub="No live signal evaluated" />
          <Stat label="M5 confirmation" value="—" sub="Arm B only" />
        </div>
        <div className="border-t border-line px-4 py-3 text-xs text-mute">No live feed is connected to this panel yet. Values are intentionally blank; no levels, signals or outcomes are fabricated.</div>
      </Panel>

      <Panel title="Forward-test results" right={<StateBadge state="prepared" label="Not started" />}>
        <div className="grid grid-cols-2 gap-3 p-4 md:grid-cols-4">
          <Stat label="Arm A paper trades" value="—" sub="No recorded executions" />
          <Stat label="Arm B paper trades" value="—" sub="No recorded executions" />
          <Stat label="Net simulated P&L" value="—" sub="Awaiting verified ledger" />
          <Stat label="Maximum risk / trade" value="1.0%" sub="Hard paper-risk ceiling" />
        </div>
        <div className="border-t border-line px-4 py-3 text-xs text-mute">Results will populate only from the persistent SMR-1 paper ledger after the feed dispatcher, strategy state recovery and execution integration are completed and tested.</div>
      </Panel>
      <p className="text-[11px] text-mute">Research display only. This page does not start collectors, generate trades, modify strategy state or send orders to MT5.</p>
    </div>
  );
}
