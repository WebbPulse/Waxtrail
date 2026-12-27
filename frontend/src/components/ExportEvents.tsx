/**
 * Exports the events the list is showing as a file: what it will hold, how far
 * it has got, and the download.
 */

import { ApiError, errorMessage } from '@webbpulse/api-client';
import { usePolledQuery } from '@webbpulse/api-client/react';
import { Button, Dialog, Field, Select, Spinner } from '@webbpulse/ui';
import { useId, useState, type FormEvent } from 'react';

import { explain, hasStatus } from '../api/errors';
import {
  ExportFormatSchema,
  type EventExport,
  type ExportError,
  type ExportFormat,
} from '../api/schemas';
import type { EventFilters } from '../api/waxtrail';
import { useOrganizationId, useSession } from '../session';
import { formatInstant, formatNumber, type TimeZoneChoice } from '../viewer/format';
import { describeFilters } from './filters';
import { useNow } from './use-now';

/** How often a running export is read, in milliseconds. */
const POLL_MS = 3_000;

/** How long after its start an export can no longer be running, in milliseconds. */
const GIVE_UP_MS = 20 * 60_000;

/** What each format is called and what its file holds. */
const FORMATS: Record<ExportFormat, { label: string; holds: string }> = {
  csv: {
    label: 'CSV',
    holds:
      'One row per event. A spreadsheet can run a value that starts with =, +, - or @ as a formula.',
  },
  jsonl: {
    label: 'JSON Lines',
    holds: 'One JSON object per line, exactly as the API returns each event.',
  },
};

/** The formats on offer. */
const FORMAT_OPTIONS = ExportFormatSchema.options.map((value) => ({
  value,
  label: FORMATS[value].label,
}));

/** What stopped an export, and what to do about it. */
const FAILURES: Record<ExportError, string> = {
  too_large:
    'The export failed because the file would be too large. Choose a shorter time range, then export again.',
  unreadable_event:
    'The export failed because an event could not be read. Verify the whole chain to find where it breaks.',
  tenant_shredded:
    'The export failed because this account’s events were permanently erased and can no longer be read.',
  internal: 'The export failed because Waxtrail had a problem. Export again.',
};

/**
 * Explains why an export could not be started.
 *
 * @param error - The error.
 * @returns The sentence to show.
 */
function explainStart(error: unknown): string {
  const fallback = 'The export could not be started. Try again.';
  if (hasStatus(error, 429) && error instanceof ApiError) {
    const minutes = Math.ceil((error.retryAfterSeconds ?? 0) / 60);
    return minutes > 0
      ? `Too many exports were started. Try again in ${formatNumber(minutes)} ${minutes === 1 ? 'minute' : 'minutes'}.`
      : 'Too many exports were started. Try again later.';
  }
  return hasStatus(error, 503) ? errorMessage(error, fallback) : explain(error, fallback);
}

/**
 * Hands a file's address to the browser to download.
 *
 * @param url - The file's address.
 */
function download(url: string): void {
  const link = document.createElement('a');
  link.href = url;
  link.rel = 'noreferrer';
  link.click();
}

/** An export the reader started. */
interface StartedExport {
  /** Its id. */
  exportId: string;
  /** Its file format. */
  format: ExportFormat;
  /** The filters it was started with. */
  filters: EventFilters;
  /** When it was started, in milliseconds. */
  startedAt: number;
}

/** Props of {@link ExportDialog}. */
interface ExportDialogProps {
  /** The filters the list is showing. */
  filters: EventFilters;
  /** The zone times are written in. */
  zone: TimeZoneChoice;
  /** Called with the export once it is running. */
  onStarted: (started: StartedExport) => void;
  /** Called when the reader backs out. */
  onClose: () => void;
}

/**
 * Says what an export will hold, asks for its format and starts it.
 *
 * @param props - The filters, the zone and the handlers.
 * @returns The dialog.
 */
function ExportDialog({ filters, zone, onStarted, onClose }: ExportDialogProps) {
  const { api } = useSession();
  const organizationId = useOrganizationId();
  const formId = useId();
  const [format, setFormat] = useState<ExportFormat>('csv');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const described = describeFilters(filters, (instant) => formatInstant(instant, zone));

  /**
   * Starts the export.
   *
   * @param event - The form's submit event.
   */
  async function submit(event: FormEvent): Promise<void> {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const { export_id: exportId } = await api.startExport(organizationId, filters, format);
      onStarted({ exportId, format, filters, startedAt: Date.now() });
    } catch (failure) {
      setBusy(false);
      setError(explainStart(failure));
    }
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) {
          onClose();
        }
      }}
      title="Export events"
      description={
        described.length === 0
          ? `Every event recorded for ${organizationId}, newest first.`
          : `The events of ${organizationId} that match every filter below, newest first.`
      }
      footer={
        <>
          <Button variant="outline" disabled={busy} onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" form={formId} loading={busy}>
            Start export
          </Button>
        </>
      }
    >
      <form
        id={formId}
        className="wt-dialog-form"
        onSubmit={(event) => {
          void submit(event);
        }}
      >
        {described.length > 0 ? (
          <dl className="wt-export-filters">
            {described.map(({ label, value }) => (
              <div key={label}>
                <dt>{label}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
        ) : null}
        <Field label="Format" hint={FORMATS[format].holds}>
          {(control) => (
            <Select
              {...control}
              options={FORMAT_OPTIONS}
              value={format}
              onValueChange={(value) => {
                setFormat(ExportFormatSchema.parse(value));
              }}
            />
          )}
        </Field>
        <p className="wt-export-proof">
          Every event carries its <code>seq</code>, <code>prev_hash</code> and <code>hash</code>, so
          its hash can be checked without Waxtrail.
        </p>
        {error ? (
          <p className="wt-dialog-error" role="alert">
            {error}
          </p>
        ) : null}
      </form>
    </Dialog>
  );
}

/** Props of {@link ExportProgress}. */
interface ExportProgressProps {
  /** The export to follow. */
  started: StartedExport;
  /** The zone times are written in. */
  zone: TimeZoneChoice;
  /** Called when the reader puts the export away. */
  onDismiss: () => void;
}

/**
 * Follows an export to its end, then offers the file or says what went wrong.
 *
 * @param props - The export, the zone and the dismiss handler.
 * @returns The status strip.
 */
function ExportProgress({ started, zone, onDismiss }: ExportProgressProps) {
  const { api, id } = useSession();
  const { exportId, format, filters, startedAt } = started;
  const [ended, setEnded] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const overdue = useNow() - startedAt > GIVE_UP_MS;
  const { data, error } = usePolledQuery<EventExport>(
    async ({ signal }) => {
      const latest = await api.readExport(exportId, signal);
      setEnded(latest.status !== 'pending');
      return latest;
    },
    {
      queryKey: ['export', id, exportId],
      enabled: !ended && !overdue,
      intervalMs: POLL_MS,
    },
  );
  const { label } = FORMATS[format];
  const scope = describeFilters(filters, (instant) => formatInstant(instant, zone))
    .map((filter) => `${filter.label}: ${filter.value}`)
    .join(', ');
  const failure =
    data?.status === 'failed'
      ? FAILURES[data.error ?? 'internal']
      : !ended && overdue
        ? 'The export did not finish in time. Export again.'
        : null;

  /** Downloads the file through a link asked for now, since links expire. */
  async function save(): Promise<void> {
    setDownloading(true);
    setDownloadError(null);
    try {
      const { download_url: url } = await api.readExport(exportId);
      if (url) {
        download(url);
      } else {
        setDownloadError('The file is no longer available. Export again.');
      }
    } catch (problem) {
      setDownloadError(
        hasStatus(problem, 404)
          ? 'The file has been deleted. Exports are kept for a day. Export again.'
          : explain(problem, 'The file could not be downloaded.'),
      );
    }
    setDownloading(false);
  }

  return (
    <div className="wt-status wt-export" data-result={failure ? 'failed' : undefined}>
      <div>
        <p role="status">
          {failure}
          {data?.status === 'complete'
            ? `${label} export ready: ${formatNumber(data.events ?? 0)} ${data.events === 1 ? 'event' : 'events'}.`
            : null}
          {data?.status !== 'complete' && !failure ? (
            <>
              <Spinner label="Exporting" /> Preparing the {label} export. Stay on this page until it
              is ready.
            </>
          ) : null}
        </p>
        <p className="wt-export-scope">{scope === '' ? 'All events' : scope}</p>
        {error && !ended && !failure ? (
          <p role="alert">{explain(error, 'Its progress could not be read.')} Still trying.</p>
        ) : null}
        {downloadError ? (
          <p className="wt-dialog-error" role="alert">
            {downloadError}
          </p>
        ) : null}
      </div>
      <div className="wt-export-actions">
        {data?.status === 'complete' ? (
          <Button
            size="sm"
            loading={downloading}
            onClick={() => {
              void save();
            }}
          >
            Download {label}
          </Button>
        ) : null}
        {ended || failure ? (
          <Button variant="ghost" size="sm" onClick={onDismiss}>
            Dismiss
          </Button>
        ) : null}
      </div>
    </div>
  );
}

/** Props of {@link ExportEvents}. */
export interface ExportEventsProps {
  /** The filters the list is showing. */
  filters: EventFilters;
  /** The zone times are written in. */
  zone: TimeZoneChoice;
}

/**
 * Exports the listed events, one export at a time. Give it a `key` that changes
 * with the session and the organization.
 *
 * @param props - The filters and the zone.
 * @returns The export button, or the export it started.
 */
export function ExportEvents({ filters, zone }: ExportEventsProps) {
  const [choosing, setChoosing] = useState(false);
  const [started, setStarted] = useState<StartedExport | null>(null);

  if (started) {
    return (
      <ExportProgress
        started={started}
        zone={zone}
        onDismiss={() => {
          setStarted(null);
        }}
      />
    );
  }
  return (
    <div className="wt-export-start">
      <Button
        variant="outline"
        size="sm"
        onClick={() => {
          setChoosing(true);
        }}
      >
        Export events
      </Button>
      {choosing ? (
        <ExportDialog
          filters={filters}
          zone={zone}
          onStarted={(next) => {
            setChoosing(false);
            setStarted(next);
          }}
          onClose={() => {
            setChoosing(false);
          }}
        />
      ) : null}
    </div>
  );
}
