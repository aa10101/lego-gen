import { Injectable, computed, inject, signal } from '@angular/core';
import { HttpBackend, HttpClient } from '@angular/common/http';
import { API } from './api';

export type ActivityStatus = 'pending' | 'ok' | 'error' | 'cancelled' | 'info' | 'warn';

export interface ActivityEntry {
  id: number;
  kind: 'request' | 'step';
  time: number; // ms epoch
  text: string;
  status: ActivityStatus;
  code?: number;
  ms?: number;
}

interface ServerEvent {
  id: number;
  t: number; // seconds epoch
  level: 'info' | 'ok' | 'warn' | 'error';
  msg: string;
}

const MAX_ENTRIES = 200;
const POLL_MS = 500;

/** Collects frontend API calls and backend progress steps for the activity panel. */
@Injectable({ providedIn: 'root' })
export class ActivityService {
  // Own client on the raw backend, so polling is not intercepted / logged itself.
  private http = new HttpClient(inject(HttpBackend));

  readonly entries = signal<ActivityEntry[]>([]);
  readonly pending = signal(0);
  readonly now = signal(Date.now());
  readonly busy = computed(() => this.pending() > 0);
  readonly lastActivity = signal(0);

  private seq = 0;
  private serverAfter = 0;
  private timer: ReturnType<typeof setInterval> | null = null;
  private polling = false;
  private idleTicks = 0;

  constructor() {
    // Start after the backend's current last event so old history is not replayed.
    this.http.get<{ last: number }>(`${API}/api/activity?after=999999999`).subscribe({
      next: (r) => (this.serverAfter = Math.max(this.serverAfter, r.last)),
      error: () => {},
    });
  }

  /**
   * A long-running task (e.g. an export job) shown as one running entry with a live timer;
   * keeps the backend steps streaming into the panel until the returned function is called.
   */
  task(label: string): (ok: boolean) => void {
    const id = this.begin('JOB', label);
    let done = false;
    return (ok: boolean) => {
      if (!done) this.end(id, ok ? 'ok' : 'error');
      done = true;
    };
  }

  begin(method: string, url: string): number {
    const id = ++this.seq;
    const t = Date.now();
    this.now.set(t);
    this.push({ id, kind: 'request', time: t, text: `${method} ${shortUrl(url)}`, status: 'pending' });
    this.pending.update((n) => n + 1);
    this.ensureTimer();
    return id;
  }

  end(id: number, status: 'ok' | 'error' | 'cancelled', code?: number) {
    const t = Date.now();
    this.entries.update((l) => l.map((e) => (e.id === id ? { ...e, status, code, ms: t - e.time } : e)));
    this.pending.update((n) => Math.max(0, n - 1));
    this.lastActivity.set(t);
  }

  clear() {
    this.entries.update((l) => l.filter((e) => e.status === 'pending'));
  }

  private push(e: ActivityEntry) {
    // Polled backend steps arrive late: keep the log in time order (stable for equal times).
    this.entries.update((l) => {
      const next = [...l, e];
      for (let i = next.length - 1; i > 0 && next[i - 1].time > next[i].time; i--) {
        [next[i - 1], next[i]] = [next[i], next[i - 1]];
      }
      return next.slice(-MAX_ENTRIES);
    });
    this.lastActivity.set(Date.now());
  }

  private ensureTimer() {
    this.idleTicks = 0;
    if (this.timer) return;
    this.poll();
    this.timer = setInterval(() => {
      this.now.set(Date.now());
      this.poll();
      // keep polling briefly after the last call ends to catch the final backend steps
      if (this.pending() === 0 && ++this.idleTicks > 3 && this.timer) {
        clearInterval(this.timer);
        this.timer = null;
      }
    }, POLL_MS);
  }

  private poll() {
    if (this.polling) return;
    this.polling = true;
    this.http.get<{ events: ServerEvent[]; last: number }>(`${API}/api/activity?after=${this.serverAfter}`).subscribe({
      next: (r) => {
        for (const ev of r.events) {
          this.serverAfter = Math.max(this.serverAfter, ev.id);
          this.push({ id: ++this.seq, kind: 'step', time: ev.t * 1000, text: ev.msg, status: ev.level });
        }
        this.polling = false;
      },
      error: () => (this.polling = false),
    });
  }
}

function shortUrl(url: string): string {
  return url.startsWith(API) ? url.slice(API.length) : url;
}
