/**
 * Running one of a workflow's actions from a button: preview, confirm, progress.
 *
 * A render's button calls `actions.runAction(key, {workers})`; the runner mounts
 * this dialog. It asks labs for a PREVIEW of exactly what would happen (which
 * workers, which bot, which text), lets the person settle anything the preview
 * needs (a bot to use, connecting Open Chat Studio), and runs the action only when
 * they confirm -- with the preview's single-use token, so what runs is what they
 * saw. The action then runs in the background; this shows it worker by worker.
 *
 * The same two steps an agent takes through the labs MCP (`workflow_run_action`):
 * see connect_labs/workflow/actions.py. Owned by the runner, not render code, so
 * no template can skip the confirmation.
 */
import React, { useCallback, useEffect, useState } from 'react';
import type {
  WorkflowActionExecution,
  WorkflowActionPreview,
  WorkflowActionWorker,
} from './types';

const POLL_MS = 1500;
const DONE = new Set(['completed', 'completed_with_errors', 'failed']);

export interface ActionRequest {
  key: string;
  label: string;
  args: { workers: WorkflowActionWorker[]; [key: string]: unknown };
  /** Offer only "Send to me (QA test)" -- `deliver_to` the viewer's own PersonalID
   * username -- and no send to the worker (case coaching on synthetic data). */
  qaOnly?: boolean;
}

/** The viewer's own PersonalID username, remembered in this browser for QA sends. */
const QA_USERNAME_KEY = 'labs.qa_personalid_username';

function rememberedQaUsername(): string {
  try {
    return window.localStorage.getItem(QA_USERNAME_KEY) || '';
  } catch {
    return '';
  }
}

function rememberQaUsername(value: string) {
  try {
    if (value) window.localStorage.setItem(QA_USERNAME_KEY, value);
  } catch {
    // A convenience only: the field just starts empty next time.
  }
}

interface Props {
  request: ActionRequest;
  actionBase: string;
  /** The scope query the action is read in (`?program_id=25`). A run page's comes
   * from its own address; a page's from the server (its owner), since a page's
   * address (`/labs/p/...`) names none. */
  scopeQuery?: string;
  executionBase: string;
  csrfToken: string;
  onClose: (execution: WorkflowActionExecution | null) => void;
}

async function send(url: string, csrfToken: string, body?: unknown) {
  const response = await fetch(url, {
    method: body === undefined ? 'GET' : 'POST',
    credentials: 'same-origin',
    headers:
      body === undefined
        ? {}
        : { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok)
    throw new Error(data.error || `Request failed (${response.status})`);
  return data;
}

export function ActionDialog({
  request,
  actionBase,
  scopeQuery,
  executionBase,
  csrfToken,
  onClose,
}: Props) {
  // The run page stamps the run's own scope on its API calls; do the same here.
  const scope = window.location.search.match(
    /[?&](opportunity_id|program_id)=\d+/,
  );
  const qs =
    scopeQuery !== undefined &&
    /^(\?[A-Za-z_]+=[A-Za-z0-9_-]+)?$/.test(scopeQuery)
      ? scopeQuery
      : scope
        ? `?${scope[0].slice(1)}`
        : '';
  // The key is a slug (the server offers no other); encoded all the same, so a key
  // can never make this dialog post anywhere but this action's own address.
  const keyPath = encodeURIComponent(request.key);
  const qaOnly = Boolean(request.qaOnly);
  const [args, setArgs] = useState(() => {
    // A QA-only send starts at the viewer's remembered username: one click sends.
    const remembered = qaOnly ? rememberedQaUsername() : '';
    return remembered && !request.args.deliver_to
      ? { ...request.args, deliver_to: remembered }
      : request.args;
  });
  const [preview, setPreview] = useState<WorkflowActionPreview | null>(null);
  const [execution, setExecution] = useState<WorkflowActionExecution | null>(
    null,
  );
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [bot, setBot] = useState('');
  // The QA redirect (`deliver_to`): a Dimagi tester sends this one conversation to
  // their own Connect app. Applying it changes the arguments, so it re-previews --
  // the confirm token is bound to them.
  const [qaTo, setQaTo] = useState(
    typeof args.deliver_to === 'string' ? args.deliver_to : '',
  );
  // Labs keeps the viewer's PersonalID username (workflow/qa_recipient.py): a QA-only
  // send that has none yet takes it from the first preview, so one click sends.
  const mine = preview?.my_personalid || '';
  useEffect(() => {
    if (qaOnly && mine && !args.deliver_to) {
      setQaTo(mine);
      setArgs({ ...args, deliver_to: mine });
    }
  }, [qaOnly, mine]); // eslint-disable-line react-hooks/exhaustive-deps
  const applyQa = (value: string) => {
    const next = { ...args };
    if (value.trim()) {
      next.deliver_to = value.trim();
      if (qaOnly) rememberQaUsername(value.trim());
    } else delete next.deliver_to;
    setArgs(next);
  };
  // QA-only: nothing is sent until it goes to the viewer, never to the worker.
  const canConfirm =
    Boolean(preview?.confirm) && (!qaOnly || Boolean(preview?.deliver_to));

  const load = useCallback(
    async (next: typeof args) => {
      setBusy(true);
      setError('');
      // A preview's token is bound to ITS arguments: never leave an older one
      // confirmable while these are being previewed (or after they are refused).
      setPreview(null);
      try {
        setPreview(
          await send(`${actionBase}${keyPath}/preview/${qs}`, csrfToken, {
            arguments: next,
          }),
        );
      } catch (e) {
        setError(
          e instanceof Error ? e.message : 'Could not preview this action',
        );
      } finally {
        setBusy(false);
      }
    },
    [actionBase, request.key, qs, csrfToken],
  );

  useEffect(() => {
    load(args);
  }, [load, args]);

  useEffect(() => {
    if (!execution || DONE.has(execution.status)) return;
    const id = window.setTimeout(async () => {
      try {
        const data = await send(`${executionBase}${execution.id}/`, csrfToken);
        setExecution(data.execution);
      } catch {
        // Retried on the next tick.
      }
    }, POLL_MS);
    return () => window.clearTimeout(id);
  }, [execution, executionBase, csrfToken]);

  const confirm = async () => {
    if (!preview?.confirm) return;
    setBusy(true);
    setError('');
    try {
      const data = await send(`${actionBase}${keyPath}/run/${qs}`, csrfToken, {
        arguments: preview.arguments,
        confirm: preview.confirm,
      });
      setExecution(data.execution);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not run this action');
    } finally {
      setBusy(false);
    }
  };

  const done = execution && DONE.has(execution.status);
  const running = execution && !done;
  const results = execution?.results || {};

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4"
      role="dialog"
      aria-modal="true"
    >
      <div className="flex max-h-[85vh] w-full max-w-lg flex-col rounded-lg bg-white shadow-xl">
        <div className="border-b border-gray-200 px-5 py-3">
          <div className="text-base font-semibold text-gray-900">
            {preview?.summary || request.label}
          </div>
          {!execution && (
            <div className="text-xs text-gray-500">
              Nothing happens until you confirm.
            </div>
          )}
        </div>

        <div className="flex-1 space-y-3 overflow-y-auto px-5 py-4 text-sm">
          {!preview && !error && (
            <div className="text-gray-500">Preparing…</div>
          )}

          {preview?.synthetic && (
            <div className="rounded bg-gray-50 p-2 text-xs text-gray-600">
              {preview.synthetic_note ||
                'Synthetic data: no message is sent; the task gets a sample conversation.'}
            </div>
          )}

          {!execution && qaOnly && preview && !preview.qa_redirect && (
            <div className="rounded bg-amber-50 p-2 text-xs text-amber-900">
              A test send goes to a Dimagi staff member&rsquo;s own phone, and
              this account cannot make one.
            </div>
          )}

          {!execution &&
            !qaOnly &&
            mine &&
            preview?.qa_redirect &&
            !args.deliver_to && (
              <button
                type="button"
                className="rounded border border-gray-300 px-3 py-1 text-sm disabled:opacity-50"
                disabled={busy}
                onClick={() => {
                  setQaTo(mine);
                  applyQa(mine);
                }}
              >
                Send to me instead ({mine})
              </button>
            )}

          {!execution && Boolean(preview?.qa_redirect || args.deliver_to) && (
            <label className="block text-xs text-gray-700">
              {qaOnly
                ? 'Send to me (QA test) — your PersonalID username, kept in Labs'
                : 'Send to me instead (QA) — your PersonalID username, kept in Labs'}
              <div className="mt-1 flex gap-2">
                <input
                  type="text"
                  className="block w-full rounded border border-gray-300 px-2 py-1 text-sm"
                  value={qaTo}
                  placeholder={
                    qaOnly
                      ? 'Your PersonalID username'
                      : 'Leave empty to send to the worker'
                  }
                  onChange={(e) => setQaTo(e.target.value)}
                />
                <button
                  type="button"
                  className="rounded border border-gray-300 px-3 text-sm disabled:opacity-50"
                  disabled={
                    busy || qaTo.trim() === String(args.deliver_to || '')
                  }
                  onClick={() => applyQa(qaTo)}
                >
                  Apply
                </button>
              </div>
            </label>
          )}

          {preview?.deliver_to && (
            <div className="rounded bg-amber-50 p-2 text-xs font-medium text-amber-900">
              QA: this conversation goes to {preview.deliver_to}, not to the
              worker.
            </div>
          )}

          {preview?.needs.includes('connect_ocs') && (
            <div className="rounded bg-amber-50 p-2 text-xs text-amber-900">
              Connect to Open Chat Studio to start these conversations.{' '}
              <a
                className="font-semibold underline"
                href={`${preview.connect_url}?next=${encodeURIComponent(window.location.pathname + window.location.search)}`}
              >
                Connect
              </a>
            </div>
          )}

          {preview?.needs.includes('bot') && (
            <label className="block text-xs text-gray-700">
              Which bot?
              {preview.unknown_bot && (
                <span className="ml-1 text-amber-700">
                  (the configured bot is not available to you)
                </span>
              )}
              <div className="mt-1 flex gap-2">
                <select
                  className="block w-full rounded border border-gray-300 px-2 py-1 text-sm"
                  value={bot}
                  onChange={(e) => setBot(e.target.value)}
                >
                  <option value="">Choose a bot</option>
                  {(preview.bot_choices || []).map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.name}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className="rounded border border-gray-300 px-3 text-sm disabled:opacity-50"
                  disabled={!bot || busy}
                  onClick={() => setArgs({ ...args, bot })}
                >
                  Use
                </button>
              </div>
            </label>
          )}

          {preview?.needs.includes('task_type') && (
            <div className="rounded bg-amber-50 p-2 text-xs text-amber-900">
              {preview.task_type_error ||
                'This Connect task type is not an active task type of the opportunity, so nothing can be assigned.'}
            </div>
          )}

          {preview?.connect_task_type && (
            <div className="text-xs text-gray-600">
              Connect task:{' '}
              <span className="font-medium text-gray-900">
                {preview.connect_task_type.name}
              </span>
              {preview.due_date ? `, due ${preview.due_date}` : ''}
            </div>
          )}

          {preview?.bot && (
            <div className="text-xs text-gray-600">
              Bot:{' '}
              <span className="font-medium text-gray-900">
                {preview.bot.name}
              </span>
            </div>
          )}

          {preview && (
            <ul className="divide-y divide-gray-100 rounded border border-gray-100">
              {preview.workers.length === 0 && (
                <li className="px-3 py-2 text-xs text-gray-500">
                  Nobody to coach: no indicator is off target or on watch.
                </li>
              )}
              {preview.workers.map((w) => {
                const r = results[w.key];
                return (
                  <li key={w.key} className="px-3 py-2">
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-medium text-gray-900">
                        {w.name}
                      </span>
                      <span
                        className={`text-xs ${
                          r?.status === 'ok'
                            ? 'text-green-700'
                            : r?.status === 'failed'
                              ? 'text-red-700'
                              : 'text-gray-500'
                        }`}
                      >
                        {r?.status === 'ok'
                          ? 'done'
                          : r?.status === 'failed'
                            ? r.error || 'failed'
                            : running
                              ? 'waiting…'
                              : ''}
                      </span>
                    </div>
                    {w.sending_to && (
                      <p className="mt-1 text-xs font-medium text-amber-700">
                        {w.sending_to}
                      </p>
                    )}
                    {w.case && w.case.topic && (
                      <div className="mt-1 text-xs text-gray-800">
                        <div className="font-medium">
                          About {w.case.case || 'this case'}:{' '}
                          <span className="font-semibold">{w.case.topic}</span>
                        </div>
                        {w.case.facts && (
                          <p className="mt-0.5 text-gray-700">{w.case.facts}</p>
                        )}
                      </div>
                    )}
                    {w.image && w.image.url && (
                      <figure className="mt-2">
                        <img
                          src={w.image.url}
                          alt={
                            w.image.caption ||
                            'The picture sent with the conversation'
                          }
                          className="w-full max-w-xs rounded border border-gray-200"
                        />
                      </figure>
                    )}
                    {w.opening && (
                      <p className="mt-1 text-xs text-gray-800">
                        <span className="font-medium">
                          First message the worker receives:
                        </span>{' '}
                        &ldquo;{w.opening}&rdquo;
                      </p>
                    )}
                    {w.briefing && w.prompt && !w.case ? (
                      <div className="mt-2 text-xs text-gray-700">
                        <div className="font-medium text-gray-800">
                          What the coach will raise
                        </div>
                        <ul className="mt-0.5 space-y-0.5">
                          {w.briefing.topics.map((t, i) => (
                            <li key={i}>
                              {t.label} — {t.figure},{' '}
                              <span
                                className={
                                  t.band === 'red'
                                    ? 'text-red-700'
                                    : t.band === 'yellow'
                                      ? 'text-amber-700'
                                      : ''
                                }
                              >
                                {t.status}
                              </span>
                              {t.parts && t.parts.length > 0 && (
                                <ul className="ml-4 text-gray-600">
                                  {t.parts.map((p, j) => (
                                    <li key={j}>
                                      {p.label} — {p.figure}, {p.status}
                                    </li>
                                  ))}
                                </ul>
                              )}
                            </li>
                          ))}
                        </ul>
                        {w.briefing.context &&
                          w.briefing.context.length > 0 && (
                            <p className="mt-1 text-gray-500">
                              <span className="font-medium">
                                Background only, not raised:
                              </span>{' '}
                              {w.briefing.context
                                .map((c) => `${c.label} (${c.figure})`)
                                .join('; ')}
                            </p>
                          )}
                        {w.briefing.note && (
                          <p className="mt-1 whitespace-pre-wrap">
                            <span className="font-medium">
                              Programme team&rsquo;s note:
                            </span>{' '}
                            {w.briefing.note}
                          </p>
                        )}
                        <details className="mt-1 text-gray-500">
                          <summary className="cursor-pointer">
                            Show the exact text sent to the coach
                          </summary>
                          <pre className="mt-1 whitespace-pre-wrap font-sans text-gray-600">
                            {w.prompt}
                          </pre>
                        </details>
                      </div>
                    ) : (
                      w.prompt &&
                      (w.case ? (
                        <details className="mt-1 text-xs text-gray-500">
                          <summary className="cursor-pointer">
                            Show the exact text sent to the coach
                          </summary>
                          <pre className="mt-1 whitespace-pre-wrap font-sans text-gray-600">
                            {w.prompt}
                          </pre>
                        </details>
                      ) : (
                        <p className="mt-1 whitespace-pre-wrap text-xs text-gray-600">
                          {w.prompt}
                        </p>
                      ))
                    )}
                  </li>
                );
              })}
            </ul>
          )}

          {preview?.skipped && preview.skipped.length > 0 && (
            <div className="text-xs text-gray-500">
              Left out:{' '}
              {preview.skipped.map((w) => `${w.name} (${w.reason})`).join(', ')}
            </div>
          )}

          {execution && (
            <div className="text-xs text-gray-600">
              {execution.status === 'failed'
                ? execution.error || 'The action failed.'
                : `${execution.progress.ok} done${execution.progress.failed ? `, ${execution.progress.failed} failed` : ''} of ${execution.progress.total}`}
            </div>
          )}
          {error && <div className="text-xs text-red-700">{error}</div>}
        </div>

        <div className="flex justify-end gap-2 border-t border-gray-200 px-5 py-3">
          {!execution && (
            <>
              <button
                type="button"
                className="rounded px-3 py-1.5 text-sm text-gray-700 hover:bg-gray-100"
                onClick={() => onClose(null)}
              >
                Cancel
              </button>
              <button
                type="button"
                className="rounded bg-indigo-600 px-3 py-1.5 text-sm font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
                disabled={busy || !canConfirm}
                onClick={confirm}
              >
                {busy
                  ? 'Working…'
                  : qaOnly
                    ? 'Send to me (QA test)'
                    : `Confirm for ${preview?.workers.length ?? ''}`}
              </button>
            </>
          )}
          {execution && (
            <button
              type="button"
              className="rounded bg-indigo-600 px-3 py-1.5 text-sm font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
              disabled={!done}
              onClick={() => onClose(execution)}
            >
              {done ? 'Close' : 'Running…'}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
