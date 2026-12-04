/**
 * One input per kind of question (tree.widgetFor), mobile-first: every target is at least 44px,
 * every input has a label, an error is announced and tied to its input (aria-describedby).
 *
 * Text and numbers are saved as you go (debounced, and at once on blur); choices, dates and the
 * rest are saved on change. The tree Formplayer answers with is the truth: inputs show its answer
 * except while someone is typing into them.
 */

import React, {
  createContext,
  memo,
  useCallback,
  useContext,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from 'react';

import { answerAltitude } from './geo';
import { Icon } from './connect-default/Icon';
import { GeoMapPicker } from './maps';
import { CaptionMedia, useMedia } from './media';
import { CcDialog } from './Screens';
import { markdownToHtml } from './text';
import type { Answer, FormNode, Widget } from './tree';
import {
  UNSUPPORTED_WIDGETS,
  datetimeAnswer,
  datetimeInputValue,
  filterChoices,
  geoAnswer,
  geoValue,
  isGroup,
  isJuncture,
  isQuestion,
  isRepeatInstance,
  isRepeatPlaceholder,
  isRequired,
  numberAnswer,
  selectedOrdinals,
  timeInputValue,
  toggleChoice,
  widgetFor,
} from './tree';

export interface QuestionHandlers {
  /** Save an answer. `debounced` = text being typed. */
  answer: (ix: string, value: Answer) => Promise<void>;
  photo: (ix: string, file: File) => Promise<void>;
  newRepeat: (ix: string) => void;
  deleteRepeat: (ix: string) => void;
  /** Text inputs register how to save what they hold, so Next / Submit can wait for them. */
  registerFlush: (ix: string, flush: (() => Promise<void>) | null) => void;
  /** A problem with what was typed, before anything is sent. */
  localError: (ix: string, message: string | null) => void;
  photoPreview: (ix: string) => string | null;
}

/**
 * Whether a save is in flight (repeat add/remove buttons wait for it). A context of its own, not
 * a field of `QuestionHandlers`, so the handlers object stays the same across saves and a
 * question re-renders only when its own node, error or handlers change (see `QuestionView`).
 */
export const BusyContext = createContext(false);

/**
 * Another surface's inputs (Player.tsx `PlayerSkin`): a widget given here replaces the default
 * one; the question around it (label, media, help, hint, error) stays. `requiredText` replaces
 * Android's words for a required question left empty.
 */
export interface QuestionSkin {
  widgets?: Partial<Record<Widget, React.ComponentType<InputProps>>>;
  requiredText?: string;
}

export const QuestionSkinContext = createContext<QuestionSkin>({});

const DEBOUNCE_MS = 700;

// Styles: static/connect_web/connect-default/commcare.css (CommCare Android's QuestionWidget and widgets).
const inputClass = 'cc-input';

/** Android's words for a required question left empty (strings.xml required_answer_error). */
export const REQUIRED_TEXT = 'Sorry, this response is required!';

export function Caption({
  node,
  as: Tag = 'span',
  className = '',
  media = true,
}: {
  node: FormNode;
  as?: any;
  className?: string;
  /** Show the caption's image / audio / video under the text (off where only text fits). */
  media?: boolean;
}) {
  const resolve = useMedia();
  const attached = media ? (
    <CaptionMedia
      image={node.caption_image}
      audio={node.caption_audio}
      video={node.caption_video}
      alt={node.caption || ''}
    />
  ) : null;
  if (node.caption_markdown) {
    return (
      <>
        <Tag
          className={className}
          dangerouslySetInnerHTML={{
            __html: markdownToHtml(node.caption_markdown, resolve),
          }}
        />
        {attached}
      </>
    );
  }
  return (
    <>
      <Tag className={className} style={{ whiteSpace: 'pre-line' }}>
        {node.caption || ''}
      </Tag>
      {attached}
    </>
  );
}

/**
 * A question's help: QuestionWidget.addHelpPlaceholder's (i) button (icon_info_outline_lightcool,
 * right-aligned under the question) opening the help in a dialog with OK (fireHelpText).
 */
function Help({ q }: { q: FormNode }) {
  const resolve = useMedia();
  const [open, setOpen] = useState(false);
  const hasMedia = [q.help_image, q.help_audio, q.help_video].some((p) =>
    resolve(p),
  );
  if (!q.help && !hasMedia) return null;
  return (
    <>
      <div className="cc-q__helpbtn">
        <button
          type="button"
          aria-label="Help"
          aria-expanded={open}
          onClick={() => setOpen(true)}
          data-testid="cw-help"
        >
          <Icon name="md_info_outline" size={24} />
        </button>
      </div>
      {open && (
        <CcDialog title="Help" onCancel={() => setOpen(false)}>
          {q.help && (
            <p className="cc-dialog__body" style={{ whiteSpace: 'pre-line' }}>
              {q.help}
            </p>
          )}
          <CaptionMedia
            image={q.help_image}
            audio={q.help_audio}
            video={q.help_video}
            alt={q.help || ''}
          />
          <div className="cc-dialog__buttons">
            <button type="button" onClick={() => setOpen(false)}>
              OK
            </button>
          </div>
        </CcDialog>
      )}
    </>
  );
}

// ---------------------------------------------------------------------------
// Typed text and numbers: local while typing, saved debounced
// ---------------------------------------------------------------------------

function useDraft(
  q: FormNode,
  handlers: QuestionHandlers,
  toText: (a: Answer | undefined) => string,
  toAnswer: (text: string) => Answer | undefined,
  invalidMessage = '',
) {
  const [text, setText] = useState(() => toText(q.answer));
  const dirty = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const latest = useRef(text);
  latest.current = text;

  // Follow the tree when nobody is typing here.
  useEffect(() => {
    if (!dirty.current) setText(toText(q.answer));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [q.answer]);

  const flush = useCallback(async () => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    if (!dirty.current) return;
    const value = toAnswer(latest.current);
    if (value === undefined) {
      handlers.localError(q.ix, invalidMessage || 'Check this answer.');
      return;
    }
    handlers.localError(q.ix, null);
    dirty.current = false;
    await handlers.answer(q.ix, value);
  }, [handlers, q.ix, toAnswer, invalidMessage]);

  useEffect(() => {
    handlers.registerFlush(q.ix, flush);
    return () => handlers.registerFlush(q.ix, null);
  }, [handlers, q.ix, flush]);

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );

  const onChange = (value: string) => {
    setText(value);
    dirty.current = true;
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      void flush();
    }, DEBOUNCE_MS);
  };
  return { text, onChange, onBlur: () => void flush() };
}

const asText = (a: Answer | undefined) =>
  a === null || a === undefined ? '' : String(a);

function TextQuestion({
  q,
  id,
  describedBy,
  handlers,
  kind,
}: InputProps & { kind: 'text' | 'phone' }) {
  const toAnswer = useCallback((t: string) => (t === '' ? null : t), []);
  const { text, onChange, onBlur } = useDraft(q, handlers, asText, toAnswer);
  const long =
    q.style?.raw === 'full' || (q.answer && String(q.answer).length > 80);
  const common = {
    id,
    value: text,
    onChange: (e: any) => onChange(e.target.value),
    onBlur,
    'aria-describedby': describedBy,
    'aria-invalid': describedBy.includes('-error') || undefined,
    'aria-required': isRequired(q) || undefined,
    className: inputClass,
  };
  if (kind === 'text' && long) return <textarea rows={4} {...common} />;
  return (
    <input
      type={kind === 'phone' ? 'tel' : 'text'}
      inputMode={kind === 'phone' ? 'numeric' : undefined}
      autoComplete="off"
      enterKeyHint="next"
      {...common}
    />
  );
}

function NumberQuestion({
  q,
  id,
  describedBy,
  handlers,
  kind,
}: InputProps & { kind: 'int' | 'longint' | 'decimal' }) {
  const toAnswer = useCallback((t: string) => numberAnswer(t, kind), [kind]);
  const message =
    kind === 'decimal' ? 'Enter a number.' : 'Enter a whole number.';
  const { text, onChange, onBlur } = useDraft(
    q,
    handlers,
    asText,
    toAnswer,
    message,
  );
  return (
    <input
      id={id}
      type="text"
      inputMode={kind === 'decimal' ? 'decimal' : 'numeric'}
      pattern={kind === 'decimal' ? '-?[0-9]*[.]?[0-9]*' : '-?[0-9]*'}
      autoComplete="off"
      enterKeyHint="next"
      value={text}
      onChange={(e) => onChange(e.target.value)}
      onBlur={onBlur}
      aria-describedby={describedBy}
      aria-invalid={describedBy.includes('-error') || undefined}
      aria-required={isRequired(q) || undefined}
      className={inputClass}
    />
  );
}

// ---------------------------------------------------------------------------
// Answered on change
// ---------------------------------------------------------------------------

export interface InputProps {
  q: FormNode;
  id: string;
  describedBy: string;
  handlers: QuestionHandlers;
}

function DateLike({
  q,
  id,
  describedBy,
  handlers,
  kind,
}: InputProps & { kind: 'date' | 'time' | 'datetime' }) {
  const fromTree =
    kind === 'date'
      ? typeof q.answer === 'string'
        ? q.answer.slice(0, 10)
        : ''
      : kind === 'time'
        ? timeInputValue(q.answer)
        : datetimeInputValue(q.answer);
  const [value, setValue] = useState(fromTree);
  useEffect(() => setValue(fromTree), [fromTree]);
  const save = (v: string) => {
    setValue(v);
    const answer =
      v === '' ? null : kind === 'datetime' ? datetimeAnswer(v) : v;
    void handlers.answer(q.ix, answer);
  };
  return (
    <div className="cc-row">
      <input
        id={id}
        type={kind === 'datetime' ? 'datetime-local' : kind}
        value={value}
        onChange={(e) => save(e.target.value)}
        aria-describedby={describedBy}
        aria-invalid={describedBy.includes('-error') || undefined}
        aria-required={isRequired(q) || undefined}
        className={inputClass}
      />
      {kind === 'date' && !value && (
        <button
          type="button"
          className="cc-outlined"
          onClick={() =>
            save(
              new Date(Date.now() - new Date().getTimezoneOffset() * 60000)
                .toISOString()
                .slice(0, 10),
            )
          }
        >
          Today
        </button>
      )}
    </div>
  );
}

function SelectOne({ q, id, describedBy, handlers }: InputProps) {
  const selected = selectedOrdinals(q.answer)[0] ?? null;
  const [optimistic, setOptimistic] = useState<number | null>(selected);
  useEffect(() => setOptimistic(selected), [selected]);
  const choose = (n: number | null) => {
    setOptimistic(n);
    void handlers.answer(q.ix, n);
  };
  return (
    <div
      role="radiogroup"
      aria-labelledby={`${id}-label`}
      aria-describedby={describedBy}
      className="cc-choices"
    >
      {(q.choices || []).map((label, i) => {
        const n = i + 1;
        const on = optimistic === n;
        return (
          <label key={n} className="cc-choice">
            <input
              type="radio"
              name={id}
              checked={on}
              onChange={() => choose(n)}
            />
            <span>{label}</span>
          </label>
        );
      })}
      {optimistic !== null && !isRequired(q) && (
        // SelectOneWidget's clear button (button.clear.title, blue_outlined_button)
        <button
          type="button"
          className="cc-outlined"
          onClick={() => choose(null)}
          aria-label="Clear the answer"
        >
          Clear
        </button>
      )}
    </div>
  );
}

function SelectMany({ q, id, describedBy, handlers }: InputProps) {
  const fromTree = selectedOrdinals(q.answer);
  const key = fromTree.join(',');
  const [chosen, setChosen] = useState<number[]>(fromTree);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => setChosen(fromTree), [key]);
  const toggle = (n: number) => {
    const next = toggleChoice(chosen, n);
    setChosen(next);
    void handlers.answer(q.ix, next.length ? next : null);
  };
  return (
    <div
      role="group"
      aria-labelledby={`${id}-label`}
      aria-describedby={describedBy}
      className="cc-choices"
    >
      {(q.choices || []).map((label, i) => {
        const n = i + 1;
        const on = chosen.includes(n);
        return (
          <label key={n} className="cc-choice">
            <input type="checkbox" checked={on} onChange={() => toggle(n)} />
            <span>{label}</span>
          </label>
        );
      })}
    </div>
  );
}

function Dropdown({ q, id, describedBy, handlers }: InputProps) {
  const selected = selectedOrdinals(q.answer)[0] ?? 0;
  return (
    <select
      id={id}
      value={selected}
      onChange={(e) =>
        void handlers.answer(q.ix, Number(e.target.value) || null)
      }
      aria-describedby={describedBy}
      aria-invalid={describedBy.includes('-error') || undefined}
      aria-required={isRequired(q) || undefined}
      className={inputClass}
    >
      <option value={0}>Choose…</option>
      {(q.choices || []).map((label, i) => (
        <option key={i + 1} value={i + 1}>
          {label}
        </option>
      ))}
    </select>
  );
}

function Combobox({ q, id, describedBy, handlers }: InputProps) {
  const choices = q.choices || [];
  const selected = selectedOrdinals(q.answer)[0] ?? null;
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(false);
  const matches = useMemo(
    () => filterChoices(choices, query).slice(0, 50),
    [choices, query],
  );
  const listId = `${id}-list`;
  const pick = (n: number | null) => {
    setQuery('');
    setOpen(false);
    void handlers.answer(q.ix, n);
  };
  return (
    <div>
      {selected !== null && (
        <div className="cc-chosen">
          <span style={{ minWidth: 0, overflowWrap: 'anywhere' }}>
            {choices[selected - 1]}
          </span>
          <button
            type="button"
            className="cc-outlined"
            style={{ marginTop: 0 }}
            onClick={() => pick(null)}
          >
            Change
          </button>
        </div>
      )}
      <input
        id={id}
        type="search"
        role="combobox"
        aria-expanded={open}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-describedby={describedBy}
        aria-invalid={describedBy.includes('-error') || undefined}
        placeholder={
          selected === null ? 'Type to search…' : 'Search to change…'
        }
        value={query}
        onFocus={() => setOpen(true)}
        onChange={(e) => {
          setQuery(e.target.value);
          setOpen(true);
        }}
        className={inputClass}
        autoComplete="off"
      />
      {open && (
        <ul id={listId} role="listbox" className="cc-listbox">
          {matches.length === 0 && <li className="cc-muted">No match</li>}
          {matches.map(({ label, ordinal }) => (
            <li
              key={ordinal}
              role="option"
              aria-selected={ordinal === selected}
            >
              <button type="button" onClick={() => pick(ordinal)}>
                {label}
              </button>
            </li>
          ))}
          {choices.length > 50 && matches.length === 50 && (
            <li className="cc-muted">Keep typing to narrow the list.</li>
          )}
        </ul>
      )}
    </div>
  );
}

function GeoQuestion({ q, describedBy, handlers }: InputProps) {
  const value = geoValue(q.answer);
  const [picking, setPicking] = useState(false);
  const busy = useContext(BusyContext);
  const [state, setState] = useState<{
    busy: boolean;
    error: string;
    accuracy: number | null;
  }>({
    busy: false,
    error: '',
    accuracy: null,
  });
  const capture = () => {
    if (!('geolocation' in navigator)) {
      setState({
        busy: false,
        error: "This browser can't share its location.",
        accuracy: null,
      });
      return;
    }
    setState({ busy: true, error: '', accuracy: null });
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setState({ busy: false, error: '', accuracy: pos.coords.accuracy });
        // All four parts, or the app sees accuracy 0 (tree.ts geoAnswer).
        void handlers.answer(q.ix, geoAnswer(pos.coords));
      },
      (err) =>
        setState({
          busy: false,
          error:
            err.code === err.PERMISSION_DENIED
              ? 'Location permission was refused. Allow it in the browser settings, then try again.'
              : "The location couldn't be found. Move to open sky and try again.",
          accuracy: null,
        }),
      { enableHighAccuracy: true, timeout: 20000, maximumAge: 0 },
    );
  };
  return (
    <div aria-describedby={describedBy}>
      {picking && (
        <GeoMapPicker
          initial={value}
          altitude={answerAltitude(q.answer)}
          busy={busy}
          onCancel={() => setPicking(false)}
          onUse={(answer) => {
            setPicking(false);
            setState({ busy: false, error: '', accuracy: null });
            void handlers.answer(q.ix, answer);
          }}
        />
      )}
      {value && !picking && (
        <p className="cc-geo">
          {value[0].toFixed(6)}, {value[1].toFixed(6)}
          {state.accuracy !== null && (
            <span style={{ marginLeft: 8 }}>
              ±{Math.round(state.accuracy)} m
            </span>
          )}
        </p>
      )}
      <div className="cc-actions" hidden={picking}>
        <button
          type="button"
          onClick={capture}
          disabled={state.busy}
          className="cc-outlined"
        >
          {state.busy
            ? 'Finding you…'
            : value
              ? 'Capture again'
              : 'Use my location'}
        </button>
        {!picking && (
          <button
            type="button"
            onClick={() => setPicking(true)}
            className="cc-outlined"
            data-testid="cw-geo-pick-map"
          >
            {value ? 'Adjust on map' : 'Pick on map'}
          </button>
        )}
        {value && !isRequired(q) && (
          <button
            type="button"
            className="cc-outlined"
            onClick={() => void handlers.answer(q.ix, null)}
          >
            Clear
          </button>
        )}
      </div>
      {state.error && (
        <p className="cc-note" role="status">
          {state.error}
        </p>
      )}
    </div>
  );
}

function PhotoQuestion({ q, id, describedBy, handlers }: InputProps) {
  const [busy, setBusy] = useState(false);
  const preview = handlers.photoPreview(q.ix);
  const inputRef = useRef<HTMLInputElement>(null);
  const onFile = async (file: File | undefined) => {
    if (!file) return;
    setBusy(true);
    try {
      await handlers.photo(q.ix, file);
    } finally {
      setBusy(false);
      if (inputRef.current) inputRef.current.value = '';
    }
  };
  const hasAnswer = !!q.answer;
  return (
    <div>
      {(preview || hasAnswer) &&
        (preview ? (
          <img
            src={preview}
            alt="The photo attached to this question"
            className="cc-photo"
          />
        ) : (
          <p className="cc-note">A photo is attached.</p>
        ))}
      <label
        htmlFor={id}
        className="cc-outlined cc-outlined--wide"
        style={{ cursor: 'pointer', opacity: busy ? 0.6 : 1 }}
      >
        {busy
          ? 'Attaching…'
          : hasAnswer || preview
            ? 'Retake photo'
            : 'Take a photo'}
        <input
          ref={inputRef}
          id={id}
          type="file"
          accept="image/*"
          capture="environment"
          className="cc-sr"
          disabled={busy}
          aria-describedby={describedBy}
          onChange={(e) => void onFile(e.target.files?.[0])}
        />
      </label>
    </div>
  );
}

const UNSUPPORTED_TEXT: Record<string, string> = {
  signature: 'Signatures',
  audio: 'Audio recordings',
  video: 'Videos',
  document: 'Document uploads',
  unsupported: 'This kind of question',
};

function Unsupported({ q, widget }: { q: FormNode; widget: string }) {
  return (
    <div className="cc-unsupported" data-testid="cw-unsupported">
      <p style={{ margin: 0, fontWeight: 500 }}>
        {UNSUPPORTED_TEXT[widget] || UNSUPPORTED_TEXT.unsupported} can't be
        captured on the web yet.
      </p>
      <p style={{ margin: '4px 0 0' }}>
        {isRequired(q)
          ? "This one is required, so this form can't be finished here. Use the CommCare app on a phone for it."
          : 'You can skip it here.'}
      </p>
    </div>
  );
}

// ---------------------------------------------------------------------------
// A question, a group, a repeat
// ---------------------------------------------------------------------------

interface QuestionViewProps {
  q: FormNode;
  error?: string;
  handlers: QuestionHandlers;
}

/**
 * Formplayer answers every answer with a whole new tree, so every question's node is a new
 * object each time. Re-render a question only when its node actually changed (or its error, or
 * the handlers): typing in one question no longer re-renders all the others. A photo question
 * always re-renders on a new node (its preview lives outside the node).
 */
export function sameQuestion(
  a: QuestionViewProps,
  b: QuestionViewProps,
): boolean {
  if (a.handlers !== b.handlers || a.error !== b.error) return false;
  if (a.q === b.q) return true;
  if (widgetFor(b.q) === 'image') return false;
  return JSON.stringify(a.q) === JSON.stringify(b.q);
}

export const QuestionView = memo(function QuestionView({
  q,
  error,
  handlers,
}: QuestionViewProps) {
  const reactId = useId();
  const skin = useContext(QuestionSkinContext);
  const id = `cwq-${reactId.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const widget = widgetFor(q);
  const errorId = `${id}-error`;
  const hintId = `${id}-hint`;
  const describedBy = [q.hint ? hintId : '', error ? errorId : '']
    .filter(Boolean)
    .join(' ');
  const labelFor =
    ['select', 'multiselect', 'geo', 'label'].includes(widget) ||
    UNSUPPORTED_WIDGETS.includes(widget)
      ? undefined
      : id;
  const LabelTag: any = labelFor ? 'label' : 'p';

  if (widget === 'label') {
    // A label (trigger) question: the question text alone (QuestionWidget's mQuestionText).
    return (
      <div className="cc-q" data-ix={q.ix} data-widget={widget}>
        <Caption node={q} as="div" className="cc-q__label" />
        <Help q={q} />
      </div>
    );
  }

  let input: React.ReactNode;
  const props = { q, id, describedBy, handlers };
  const Custom = skin.widgets?.[widget];
  if (Custom) input = <Custom {...props} />;
  else
    switch (widget) {
      case 'text':
      case 'phone':
        input = <TextQuestion {...props} kind={widget} />;
        break;
      case 'int':
      case 'longint':
      case 'decimal':
        input = <NumberQuestion {...props} kind={widget} />;
        break;
      case 'date':
      case 'time':
      case 'datetime':
        input = <DateLike {...props} kind={widget} />;
        break;
      case 'select':
        input = <SelectOne {...props} />;
        break;
      case 'dropdown':
        input = <Dropdown {...props} />;
        break;
      case 'combobox':
        input = <Combobox {...props} />;
        break;
      case 'multiselect':
        input = <SelectMany {...props} />;
        break;
      case 'geo':
        input = <GeoQuestion {...props} />;
        break;
      case 'image':
        input = <PhotoQuestion {...props} />;
        break;
      default:
        input = <Unsupported q={q} widget={widget} />;
    }

  // QuestionWidget.java: the question text, its media, the help (i), the hint, the widget; an
  // invalid answer turns the whole widget into strong_warning_backdrop with the message in a
  // question_warning_text_view band under it.
  return (
    <div
      className={`cc-q${error ? ' cc-q--invalid' : ''}`}
      data-ix={q.ix}
      data-widget={widget}
    >
      <LabelTag id={`${id}-label`} htmlFor={labelFor} className="cc-q__label">
        <Caption node={q} media={false} />
        {isRequired(q) && <span className="cc-sr"> (required)</span>}
      </LabelTag>
      {/* Outside the label, so tapping a picture or the audio controls doesn't focus the input. */}
      <CaptionMedia
        image={q.caption_image}
        audio={q.caption_audio}
        video={q.caption_video}
        alt={q.caption || ''}
      />
      <Help q={q} />
      {q.hint && (
        <p id={hintId} className="cc-q__hint">
          {q.hint}
        </p>
      )}
      {input}
      {error && (
        <p id={errorId} role="alert" className="cc-q__warning">
          {error === 'An answer is required.'
            ? skin.requiredText || REQUIRED_TEXT
            : error}
        </p>
      )}
    </div>
  );
}, sameQuestion);

export function NodeView({
  node,
  errors,
  handlers,
}: {
  node: FormNode;
  errors: Record<string, string>;
  handlers: QuestionHandlers;
}) {
  if (isQuestion(node))
    return (
      <QuestionView q={node} error={errors[node.ix]} handlers={handlers} />
    );
  if (isGroup(node)) {
    return (
      <section className="cc-subgroup" aria-label={node.caption || undefined}>
        {node.caption && <Caption node={node} as="h3" />}
        {(node.children || []).map((child) => (
          <NodeView
            key={child.ix}
            node={child}
            errors={errors}
            handlers={handlers}
          />
        ))}
      </section>
    );
  }
  if (isRepeatInstance(node) || isRepeatPlaceholder(node) || isJuncture(node)) {
    return <RepeatView nodes={[node]} errors={errors} handlers={handlers} />;
  }
  return null;
}

/** A repeat: its instances as cards (each removable when the form allows), then "add another". */
export function RepeatView({
  nodes,
  errors,
  handlers,
}: {
  nodes: FormNode[];
  errors: Record<string, string>;
  handlers: QuestionHandlers;
}) {
  const items: React.ReactNode[] = [];
  for (const node of nodes) {
    if (isJuncture(node)) {
      for (const instance of node.children || []) {
        items.push(
          <RepeatInstance
            key={instance.ix}
            node={instance}
            canDelete
            errors={errors}
            handlers={handlers}
          />,
        );
      }
      items.push(
        <AddRepeat
          key={`${node.ix}-add`}
          ix={node.ix}
          text={node['add-choice'] || 'Add another'}
          handlers={handlers}
        />,
      );
    } else if (isRepeatPlaceholder(node)) {
      items.push(
        <AddRepeat
          key={node.ix}
          ix={node.ix}
          text={node['add-choice'] || `Add ${node.caption || 'another'}`}
          handlers={handlers}
        />,
      );
    } else {
      items.push(
        <RepeatInstance
          key={node.ix}
          node={node}
          canDelete={!!node.delete}
          errors={errors}
          handlers={handlers}
        />,
      );
    }
  }
  return <div>{items}</div>;
}

function RepeatInstance({
  node,
  canDelete,
  errors,
  handlers,
}: {
  node: FormNode;
  canDelete: boolean;
  errors: Record<string, string>;
  handlers: QuestionHandlers;
}) {
  const busy = useContext(BusyContext);
  return (
    <section
      className="cc-repeat"
      aria-label={node.caption || 'Repeat'}
      data-ix={node.ix}
    >
      <div className="cc-repeat__head">
        <Caption node={node} as="h3" />
        {canDelete && (
          <button
            type="button"
            disabled={busy}
            onClick={() => {
              if (window.confirm(`Remove “${node.caption || 'this entry'}”?`))
                handlers.deleteRepeat(node.ix);
            }}
            className="cc-outlined"
            style={{ marginTop: 0 }}
          >
            Remove
          </button>
        )}
      </div>
      <div>
        {(node.children || []).map((child) => (
          <NodeView
            key={child.ix}
            node={child}
            errors={errors}
            handlers={handlers}
          />
        ))}
      </div>
    </section>
  );
}

function AddRepeat({
  ix,
  text,
  handlers,
}: {
  ix: string;
  text: string;
  handlers: QuestionHandlers;
}) {
  const busy = useContext(BusyContext);
  return (
    <button
      type="button"
      disabled={busy}
      onClick={() => handlers.newRepeat(ix)}
      className="cc-outlined cc-repeat__add"
    >
      {text}
    </button>
  );
}
