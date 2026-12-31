import { HttpErrorResponse, HttpInterceptorFn, HttpResponse } from '@angular/common/http';
import { inject } from '@angular/core';
import { TimeoutError, catchError, finalize, tap, throwError, timeout } from 'rxjs';
import { ActivityService } from './activity.service';
import { ClientLogService } from './client-log.service';

/** No API call may wait longer than this (requirement: web requests max 20 s). */
export const REQUEST_TIMEOUT_MS = 20_000;

/**
 * For every API call: record it in the activity panel (method, path, status, duration),
 * end it after REQUEST_TIMEOUT_MS, and report failures to frontend.log.
 */
export const activityInterceptor: HttpInterceptorFn = (req, next) => {
  const activity = inject(ActivityService);
  const log = inject(ClientLogService);
  const id = activity.begin(req.method, req.urlWithParams);
  const started = Date.now();
  let done = false;
  return next(req).pipe(
    timeout({ first: REQUEST_TIMEOUT_MS }),
    catchError((e) => {
      if (e instanceof TimeoutError) {
        // same shape as a server error so callers handle both alike
        return throwError(() => new HttpErrorResponse({
          url: req.urlWithParams, status: 504, statusText: 'Timeout',
          error: { detail: `No response within ${REQUEST_TIMEOUT_MS / 1000} s` },
        }));
      }
      return throwError(() => e);
    }),
    tap({
      next: (ev) => {
        if (ev instanceof HttpResponse) {
          done = true;
          activity.end(id, 'ok', ev.status);
        }
      },
      error: (e: HttpErrorResponse) => {
        done = true;
        activity.end(id, 'error', e.status);
        log.error(`API ${req.method} ${req.urlWithParams} failed: ${e.status} ${errorDetail(e)}`,
          { ms: Date.now() - started });
      },
    }),
    finalize(() => {
      if (!done) activity.end(id, 'cancelled');
    }),
  );
};

/** Readable message from an HttpErrorResponse; JSON, text or ArrayBuffer bodies. */
export function errorDetail(e: unknown, fallback = 'Request failed'): string {
  const err = (e as HttpErrorResponse)?.error;
  try {
    if (err instanceof ArrayBuffer) return JSON.parse(new TextDecoder().decode(err)).detail ?? fallback;
    if (typeof err === 'string') return JSON.parse(err).detail ?? err;
    if (err?.detail) return String(err.detail);
  } catch {
    /* not JSON */
  }
  return (e as HttpErrorResponse)?.message ?? fallback;
}
