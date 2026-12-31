import { ApplicationConfig, ErrorHandler, provideBrowserGlobalErrorListeners } from '@angular/core';
import { provideHttpClient, withInterceptors } from '@angular/common/http';
import { activityInterceptor } from './activity.interceptor';
import { LoggingErrorHandler } from './client-log.service';

export const appConfig: ApplicationConfig = {
  providers: [
    provideBrowserGlobalErrorListeners(),
    provideHttpClient(withInterceptors([activityInterceptor])),
    { provide: ErrorHandler, useClass: LoggingErrorHandler },
  ],
};
