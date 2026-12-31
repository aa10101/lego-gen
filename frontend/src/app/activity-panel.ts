import { Component, ElementRef, computed, effect, inject, signal, viewChild } from '@angular/core';
import { DatePipe } from '@angular/common';
import { ActivityEntry, ActivityService } from './activity.service';

const LINGER_MS = 4000;

/** Floating corner panel with rolling API calls and backend steps. */
@Component({
  selector: 'app-activity-panel',
  imports: [DatePipe],
  template: `
    <div class="act" [class.open]="open()" (mouseenter)="hover.set(true)" (mouseleave)="hover.set(false)">
      <div class="head">
        @if (a.busy()) {
          <span class="spin"></span>
          <span>Working… {{ a.pending() }} call{{ a.pending() === 1 ? '' : 's' }} running</span>
        } @else {
          <span class="dot"></span>
          <span>Activity</span>
        }
        <span class="count">{{ a.entries().length }}</span>
        @if (open() && !a.busy()) {
          <button class="clear" (click)="a.clear()" title="Clear log">clear</button>
        }
      </div>
      @if (open()) {
        <ol class="log" #list>
          @for (e of a.entries(); track e.id) {
            <li [class]="e.kind + ' ' + e.status">
              <span class="time">{{ e.time | date: 'HH:mm:ss' }}</span>
              <span class="icon">{{ icon(e) }}</span>
              <span class="text" [title]="e.text">{{ e.text }}</span>
              <span class="meta">{{ meta(e) }}</span>
            </li>
          } @empty {
            <li class="empty">No activity yet.</li>
          }
        </ol>
      }
    </div>
  `,
  styles: `
    .act { position: fixed; right: 12px; bottom: 12px; z-index: 50; width: 140px; background: rgba(18, 36, 49, 0.92);
      color: #d6e9f1; border: 1px solid #2f5c75; border-radius: 6px; font: 11px/1.35 ui-monospace, Consolas, monospace;
      box-shadow: 0 4px 16px rgba(0,0,0,.35); transition: width .15s; }
    .act.open { width: 520px; }
    .head { display: flex; align-items: center; gap: 6px; padding: 5px 8px; cursor: default; white-space: nowrap; }
    .count { margin-left: auto; background: #2f5c75; border-radius: 8px; padding: 0 6px; }
    .clear { background: none; border: 1px solid #3a7391; color: #bcddeb; border-radius: 3px; padding: 0 5px; font: inherit; cursor: pointer; flex: 0; }
    .dot { width: 8px; height: 8px; border-radius: 50%; background: #6fc3e0; }
    .spin { width: 10px; height: 10px; border: 2px solid #6fc3e0; border-top-color: transparent; border-radius: 50%; animation: s .8s linear infinite; }
    @keyframes s { to { transform: rotate(360deg); } }
    .log { list-style: none; margin: 0; padding: 0 0 4px; max-height: 240px; overflow-y: auto; border-top: 1px solid #2f5c75; }
    li { display: grid; grid-template-columns: 58px 14px 1fr auto; gap: 4px; padding: 1px 8px; }
    li.step .text { color: #a9c7d4; }
    li.request .text { color: #e3f2f9; font-weight: 600; }
    .time { color: #6f8fa0; }
    .text { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .meta { color: #86a8ba; white-space: nowrap; }
    li.pending .icon, li.pending .meta { color: #ffd166; }
    li.ok .icon { color: #7bd88f; }
    li.error .icon, li.error .meta, li.error .text { color: #ff7b7b; }
    li.warn .icon, li.warn .text { color: #ffb86b; }
    li.cancelled { opacity: .6; }
    li.empty { display: block; color: #6f8fa0; }
  `,
})
export class ActivityPanel {
  protected readonly a = inject(ActivityService);
  protected readonly hover = signal(false);
  private readonly list = viewChild<ElementRef<HTMLOListElement>>('list');

  /** Expanded while loading, briefly afterwards, and whenever hovered. */
  protected readonly open = computed(
    () => this.hover() || this.a.busy() || this.a.now() - this.a.lastActivity() < LINGER_MS,
  );

  constructor() {
    // keep the newest line visible unless the user is reading (hovering)
    effect(() => {
      this.a.entries();
      const el = this.list()?.nativeElement;
      if (el && !this.hover()) queueMicrotask(() => (el.scrollTop = el.scrollHeight));
    });
    // tick so "linger" closes the panel after loading finishes
    setInterval(() => this.a.now.set(Date.now()), 1000);
  }

  protected icon(e: ActivityEntry): string {
    switch (e.status) {
      case 'pending': return '…';
      case 'ok': return '✓';
      case 'error': return '✗';
      case 'warn': return '!';
      case 'cancelled': return '–';
      default: return '·';
    }
  }

  protected meta(e: ActivityEntry): string {
    if (e.kind !== 'request') return '';
    if (e.status === 'pending') return `${(Math.max(0, this.a.now() - e.time) / 1000).toFixed(1)}s`;
    const dur = e.ms === undefined ? '' : e.ms < 1000 ? `${e.ms} ms` : `${(e.ms / 1000).toFixed(1)} s`;
    return e.status === 'cancelled' ? 'cancelled' : `${e.code ?? ''} · ${dur}`;
  }
}
