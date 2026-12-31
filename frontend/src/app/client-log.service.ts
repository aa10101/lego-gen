import { ErrorHandler, Injectable, inject } from '@angular/core';
import { HttpBackend, HttpClient } from '@angular/common/http';
import { API } from './api';

type Level = 'debug' | 'info' | 'warn' | 'error';
interface Entry { level: Level; message: string; context?: Record<string, unknown>; }

const FLUSH_MS = 2000;
const MAX_QUEUE = 200;

/** Sends frontend log entries to the backend (written to logs/frontend.log) in small batches. */
@Injectable({ providedIn: 'root' })
export class ClientLogService {
  // raw client: log shipping must not go through the interceptors (no loops, no activity entries)
  private http = new HttpClient(inject(HttpBackend));
  private queue: Entry[] = [];
  private timer: ReturnType<typeof setTimeout> | null = null;

  info(message: string, context?: Record<string, unknown>) { this.add('info', message, context); }
  warn(message: string, context?: Record<string, unknown>) { this.add('warn', message, context); }
  error(message: string, context?: Record<string, unknown>) { this.add('error', message, context); }

  private add(level: Level, message: string, context?: Record<string, unknown>) {
    (level === 'error' ? console.error : level === 'warn' ? console.warn : console.info)(`[${level}] ${message}`, context ?? '');
    if (this.queue.length >= MAX_QUEUE) this.queue.shift(); // never grow without bound
    this.queue.push({ level, message: message.slice(0, 2000), context });
    if (!this.timer) this.timer = setTimeout(() => this.flush(), FLUSH_MS);
  }

  private flush() {
    this.timer = null;
    while (this.queue.length) {
      const entries = this.queue.splice(0, 50);
      this.http.post(`${API}/api/client-log`, { entries }).subscribe({ error: () => {} });
    }
  }
}

/** Uncaught exceptions in the UI also end up in frontend.log. */
@Injectable()
export class LoggingErrorHandler implements ErrorHandler {
  private log = inject(ClientLogService);

  handleError(error: unknown): void {
    const e = error as { message?: string; stack?: string };
    this.log.error(`Uncaught: ${e?.message ?? String(error)}`, { stack: e?.stack?.slice(0, 1500) });
  }
}
