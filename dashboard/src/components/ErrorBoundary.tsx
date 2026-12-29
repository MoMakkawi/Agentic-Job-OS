import React from 'react';

interface ErrorBoundaryState {
  hasError: boolean;
  message: string;
}

export default class ErrorBoundary extends React.Component<
  { children: React.ReactNode },
  ErrorBoundaryState
> {
  constructor(props: { children: React.ReactNode }) {
    super(props);
    this.state = { hasError: false, message: '' };
  }

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return {
      hasError: true,
      message: error?.message || 'An unexpected rendering error occurred.',
    };
  }

  componentDidCatch(error: Error, info: React.ErrorInfo): void {
    console.error('Dashboard render error:', error, info);
  }

  handleRetry = (): void => {
    this.setState({ hasError: false, message: '' });
  };

  handleGoHome = (): void => {
    window.location.href = '/';
  };

  render(): React.ReactNode {
    if (this.state.hasError) {
      return (
        <div className="flex-1 min-h-0 flex items-center justify-center p-xl bg-canvas">
          <div className="ui-card max-w-md w-full p-xl flex flex-col gap-md">
            <div className="flex items-center gap-sm">
              <span className="w-2.5 h-2.5 rounded-full bg-danger-solid shrink-0" aria-hidden="true" />
              <h1 className="font-headline text-headline-md text-on-canvas">Something went wrong</h1>
            </div>
            <p className="font-body text-body-sm text-on-surface-secondary">
              This view crashed while rendering. You can try reloading this screen or return to Overview.
            </p>
            <div className="px-md py-sm rounded-sm bg-surface border border-border-subtle font-mono text-mono-xs text-on-tier-d break-words">
              {this.state.message}
            </div>
            <div className="flex items-center gap-sm pt-xs">
              <button type="button" onClick={this.handleRetry} className="ui-btn-primary">
                Try Again
              </button>
              <button type="button" onClick={this.handleGoHome} className="ui-btn-secondary">
                Back to Overview
              </button>
            </div>
          </div>
        </div>
      );
    }

    return this.props.children;
  }
}
