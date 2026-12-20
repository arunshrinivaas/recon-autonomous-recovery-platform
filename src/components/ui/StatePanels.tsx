import { AlertCircle, Inbox, Loader2, RefreshCw } from "lucide-react";

export function LoadingState({ label = "Loading records..." }: { label?: string }) {
  return (
    <div className="flex items-center justify-center border border-[#D8D8D8] bg-white px-6 py-14">
      <div className="flex items-center gap-3 text-sm text-[#777777]">
        <Loader2 className="h-4 w-4 animate-spin text-[#111111]" />
        <span>{label}</span>
      </div>
    </div>
  );
}

export function EmptyState({
  title,
  description,
}: {
  title: string;
  description: string;
}) {
  return (
    <div className="border border-[#D8D8D8] bg-[#F7F7F7] px-6 py-12 text-center">
      <Inbox className="mx-auto h-5 w-5 text-[#777777]" strokeWidth={1.5} />
      <p className="mt-3 text-sm font-medium text-[#111111]">{title}</p>
      <p className="mx-auto mt-1 max-w-md text-xs leading-relaxed text-[#777777]">
        {description}
      </p>
    </div>
  );
}

export function ErrorState({
  message,
  onRetry,
  onEnableDemo,
  showDemoOption = false,
}: {
  message: string;
  onRetry?: () => void;
  onEnableDemo?: () => void;
  showDemoOption?: boolean;
}) {
  return (
    <div className="border border-[#111111] bg-white p-6">
      <div className="flex items-start gap-3">
        <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-[#111111]" />
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium text-[#111111]">
            Unable to load data
          </p>
          <p className="mt-1 text-xs leading-relaxed text-[#777777]">
            {message}
          </p>
          <div className="mt-4 flex flex-wrap gap-2">
            {onRetry ? (
              <button
                type="button"
                onClick={onRetry}
                className="inline-flex items-center gap-1.5 border border-[#111111] bg-[#111111] px-3 py-1.5 text-xs font-medium text-white"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                Retry
              </button>
            ) : null}
            {showDemoOption && onEnableDemo ? (
              <button
                type="button"
                onClick={onEnableDemo}
                className="inline-flex items-center border border-[#D8D8D8] bg-white px-3 py-1.5 text-xs font-medium text-[#111111] hover:border-[#111111]"
              >
                Enter Demonstration Mode
              </button>
            ) : null}
          </div>
        </div>
      </div>
    </div>
  );
}
