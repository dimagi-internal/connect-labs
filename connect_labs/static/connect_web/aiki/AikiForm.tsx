/**
 * Aiki's form (the player's form screen under the Aiki surface): one question per screen with the
 * family and the form named at the top, the section (group) over the question, "Step x of y" and a
 * bar, a prominent language switch, large option tiles, photo and location as moments of their
 * own, plain-words errors beside the question, and big Back / Next held at the bottom.
 *
 * Only presentation lives here: the form's state machine, saving, submitting and the location
 * check are Player.tsx's FormScreen (shared with the default surface); the questions' labels,
 * media, help, hints and text inputs are Questions.tsx's, with Aiki's inputs swapped in through
 * `QuestionSkinContext`. Styles: static/connect_web/aiki/player.css (`akp-`).
 */
import React, { useContext, useEffect, useRef, useState } from 'react';

import { AudioButtonContext } from '../media';
import { PageBody } from '../Player';
import type { FormViewProps } from '../Player';
import { BusyContext, QuestionSkinContext } from '../Questions';
import type { InputProps, QuestionSkin } from '../Questions';
import { answerAltitude } from '../geo';
import { languageName } from '../text';
import {
  geoAnswer,
  geoValue,
  isRequired,
  questions,
  selectedOrdinals,
  toggleChoice,
} from '../tree';
import { AikiGeoPicker } from './AikiMaps';
import { AkIcon } from './icons';
import { REQUIRED_PLAIN, answerText, stepProgress, stepText } from './logic';

// ---------------------------------------------------------------------------
// Small pieces
// ---------------------------------------------------------------------------

/** A modal dialog: a title, a sentence, and its buttons. Escape and the scrim cancel. */
export function AkDialog({
  title,
  icon,
  children,
  onCancel,
  testId,
}: {
  title: string;
  icon?: string;
  children: React.ReactNode;
  onCancel: () => void;
  testId?: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    ref.current?.querySelector<HTMLElement>('button')?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onCancel();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onCancel]);
  return (
    <div
      className="akp-scrim"
      onClick={(e) => {
        if (e.target === e.currentTarget) onCancel();
      }}
    >
      <div
        ref={ref}
        className="akp-dialog"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="akp-dialog-title"
        data-testid={testId}
      >
        {icon && (
          <span className="akp-dialog__icon" aria-hidden="true">
            <AkIcon name={icon} size={30} />
          </span>
        )}
        <h2 id="akp-dialog-title" className="akp-dialog__title">
          {title}
        </h2>
        {children}
      </div>
    </div>
  );
}

/** A question's audio prompt as a big Listen button (media.tsx `AudioButtonContext`). */
export function ListenButton({ src }: { src: string }) {
  const audio = useRef<HTMLAudioElement | null>(null);
  const [playing, setPlaying] = useState(false);
  useEffect(
    () => () => {
      audio.current?.pause();
    },
    [],
  );
  const toggle = () => {
    if (!audio.current) {
      audio.current = new Audio(src);
      audio.current.addEventListener('ended', () => setPlaying(false));
      audio.current.addEventListener('pause', () => setPlaying(false));
      audio.current.addEventListener('play', () => setPlaying(true));
    }
    if (playing) audio.current.pause();
    else {
      audio.current.currentTime = 0;
      void audio.current.play().catch(() => setPlaying(false));
    }
  };
  return (
    <button
      type="button"
      className={`akp-listen${playing ? ' akp-listen--on' : ''}`}
      onClick={toggle}
      aria-pressed={playing}
      data-media="audio"
    >
      <AkIcon name="volume" size={26} />
      {playing ? 'Stop' : 'Listen'}
    </button>
  );
}

// ---------------------------------------------------------------------------
// Inputs (Questions.tsx `QuestionSkin.widgets`)
// ---------------------------------------------------------------------------

function SelectTiles({ q, id, describedBy, handlers }: InputProps) {
  const selected = selectedOrdinals(q.answer)[0] ?? null;
  const [picked, setPicked] = useState<number | null>(selected);
  useEffect(() => setPicked(selected), [selected]);
  const choose = (n: number | null) => {
    setPicked(n);
    void handlers.answer(q.ix, n);
  };
  return (
    <div
      role="radiogroup"
      aria-labelledby={`${id}-label`}
      aria-describedby={describedBy || undefined}
      className="akp-options"
    >
      {(q.choices || []).map((label, i) => {
        const n = i + 1;
        const on = picked === n;
        return (
          <label
            key={n}
            className={`akp-option${on ? ' akp-option--on' : ''}`}
            data-testid="akp-option"
          >
            <input
              type="radio"
              name={id}
              checked={on}
              onChange={() => choose(n)}
              className="ak-sr"
            />
            <span className="akp-option__mark" aria-hidden="true">
              {on && <AkIcon name="check" size={22} />}
            </span>
            <span className="akp-option__text">{label}</span>
          </label>
        );
      })}
      {picked !== null && !isRequired(q) && (
        <button
          type="button"
          className="akp-textbtn"
          onClick={() => choose(null)}
        >
          Clear the answer
        </button>
      )}
    </div>
  );
}

function MultiTiles({ q, id, describedBy, handlers }: InputProps) {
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
      aria-describedby={describedBy || undefined}
      className="akp-options"
    >
      <p className="akp-options__hint">Choose all that apply</p>
      {(q.choices || []).map((label, i) => {
        const n = i + 1;
        const on = chosen.includes(n);
        return (
          <label
            key={n}
            className={`akp-option akp-option--multi${on ? ' akp-option--on' : ''}`}
          >
            <input
              type="checkbox"
              checked={on}
              onChange={() => toggle(n)}
              className="ak-sr"
            />
            <span className="akp-option__mark" aria-hidden="true">
              {on && <AkIcon name="check" size={22} />}
            </span>
            <span className="akp-option__text">{label}</span>
          </label>
        );
      })}
    </div>
  );
}

function PhotoMoment({ q, id, describedBy, handlers }: InputProps) {
  const [busy, setBusy] = useState(false);
  const preview = handlers.photoPreview(q.ix);
  const input = useRef<HTMLInputElement>(null);
  const has = !!q.answer || !!preview;
  const onFile = async (file: File | undefined) => {
    if (!file) return;
    setBusy(true);
    try {
      await handlers.photo(q.ix, file);
    } finally {
      setBusy(false);
      if (input.current) input.current.value = '';
    }
  };
  const picker = (
    <input
      ref={input}
      id={id}
      type="file"
      accept="image/*"
      capture="environment"
      className="ak-sr"
      disabled={busy}
      aria-describedby={describedBy || undefined}
      onChange={(e) => void onFile(e.target.files?.[0])}
    />
  );
  if (!has)
    return (
      <label
        htmlFor={id}
        className={`akp-moment${busy ? ' akp-moment--busy' : ''}`}
        data-testid="akp-photo"
      >
        <span className="akp-moment__icon" aria-hidden="true">
          <AkIcon name="camera" size={40} />
        </span>
        <span className="akp-moment__title">
          {busy ? 'Saving the photo…' : 'Take a photo'}
        </span>
        <span className="akp-moment__sub">Opens the camera</span>
        {picker}
      </label>
    );
  return (
    <div className="akp-captured" data-testid="akp-photo">
      {preview ? (
        <img
          src={preview}
          alt="The photo you took"
          className="akp-captured__img"
        />
      ) : (
        <span className="akp-captured__placeholder" aria-hidden="true">
          <AkIcon name="camera" size={40} />
        </span>
      )}
      <p className="akp-captured__status">
        <AkIcon name="check_circle" size={22} />
        {busy ? 'Saving the new photo…' : 'Photo saved'}
      </p>
      <label htmlFor={id} className="ak-btn ak-btn--ghost ak-btn--block">
        <AkIcon name="camera" size={22} />
        Take it again
        {picker}
      </label>
    </div>
  );
}

function GeoMoment({ q, describedBy, handlers }: InputProps) {
  const value = geoValue(q.answer);
  const busy = useContext(BusyContext);
  // "Pick on the map", as the default surface's location question has it (maps.tsx GeoMapPicker).
  const [picking, setPicking] = useState(false);
  const [state, setState] = useState<{
    finding: boolean;
    error: string;
    accuracy: number | null;
  }>({ finding: false, error: '', accuracy: null });
  const capture = () => {
    if (!('geolocation' in navigator)) {
      setState({
        finding: false,
        error: "This phone's browser can't share its location.",
        accuracy: null,
      });
      return;
    }
    setState({ finding: true, error: '', accuracy: null });
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setState({ finding: false, error: '', accuracy: pos.coords.accuracy });
        void handlers.answer(q.ix, geoAnswer(pos.coords));
      },
      (err) =>
        setState({
          finding: false,
          error:
            err.code === err.PERMISSION_DENIED
              ? 'The phone did not allow its location. Allow location for this site in the browser, then try again.'
              : "The location couldn't be found. Step outside, away from walls, and try again.",
          accuracy: null,
        }),
      { enableHighAccuracy: true, timeout: 20000, maximumAge: 0 },
    );
  };
  const error = state.error && (
    <p className="akp-moment__error" role="status">
      <AkIcon name="error" size={20} />
      {state.error}
    </p>
  );
  const pickOnMap = (
    <button
      type="button"
      className="ak-btn ak-btn--ghost"
      onClick={() => setPicking(true)}
      disabled={busy}
      data-testid="cw-geo-pick-map"
    >
      <AkIcon name="map" size={22} />
      Pick on the map
    </button>
  );
  if (picking)
    return (
      <div aria-describedby={describedBy || undefined}>
        <AikiGeoPicker
          initial={value}
          altitude={answerAltitude(q.answer)}
          busy={busy}
          onCancel={() => setPicking(false)}
          onUse={(answer) => {
            setPicking(false);
            setState({ finding: false, error: '', accuracy: null });
            void handlers.answer(q.ix, answer);
          }}
        />
      </div>
    );
  if (!value)
    return (
      <div aria-describedby={describedBy || undefined}>
        <button
          type="button"
          className={`akp-moment${state.finding ? ' akp-moment--busy' : ''}`}
          onClick={capture}
          disabled={state.finding || busy}
          data-testid="akp-geo"
        >
          <span
            className="akp-moment__icon akp-moment__icon--pin"
            aria-hidden="true"
          >
            <AkIcon name="pin" size={40} />
          </span>
          <span className="akp-moment__title">
            {state.finding ? 'Finding where you are…' : 'Record the location'}
          </span>
          <span className="akp-moment__sub">
            {state.finding
              ? 'Hold the phone still'
              : 'Stand at the house, outside if you can'}
          </span>
        </button>
        {error}
        <div className="akp-geo-alt">{pickOnMap}</div>
      </div>
    );
  return (
    <div
      className="akp-captured"
      aria-describedby={describedBy || undefined}
      data-testid="akp-geo"
    >
      <span className="akp-captured__map" aria-hidden="true">
        <AkIcon name="pin" size={44} />
      </span>
      <p className="akp-captured__status">
        <AkIcon name="check_circle" size={22} />
        Location recorded
      </p>
      <p className="akp-captured__detail">
        {state.accuracy !== null && `Within ${Math.round(state.accuracy)} m · `}
        {value[0].toFixed(5)}, {value[1].toFixed(5)}
      </p>
      <div className="akp-captured__actions">
        <button
          type="button"
          className="ak-btn ak-btn--ghost"
          onClick={capture}
          disabled={state.finding || busy}
        >
          <AkIcon name="my_location" size={22} />
          {state.finding ? 'Finding…' : 'Record again'}
        </button>
        {pickOnMap}
        {!isRequired(q) && (
          <button
            type="button"
            className="akp-textbtn"
            onClick={() => void handlers.answer(q.ix, null)}
          >
            Remove
          </button>
        )}
      </div>
      {error}
    </div>
  );
}

export const AIKI_QUESTIONS: QuestionSkin = {
  widgets: {
    select: SelectTiles,
    multiselect: MultiTiles,
    image: PhotoMoment,
    geo: GeoMoment,
  },
  requiredText: REQUIRED_PLAIN,
};

// ---------------------------------------------------------------------------
// The language switch
// ---------------------------------------------------------------------------

function LanguageSwitch({
  langs,
  lang,
  disabled,
  onChange,
}: {
  langs: string[];
  lang: string | null;
  disabled: boolean;
  onChange: (lang: string) => void;
}) {
  const [choosing, setChoosing] = useState(false);
  if (langs.length < 2) return null;
  const name = (l: string) => {
    const n = languageName(l, 'en');
    return n === l ? l.toUpperCase() : n;
  };
  if (langs.length <= 3)
    return (
      <div
        className="akp-lang"
        role="group"
        aria-label="Language of the questions"
      >
        <AkIcon name="translate" size={20} />
        {langs.map((l) => (
          <button
            key={l}
            type="button"
            aria-pressed={l === lang}
            disabled={disabled}
            onClick={() => l !== lang && onChange(l)}
            className="akp-lang__btn"
            data-testid="akp-lang"
          >
            {name(l)}
          </button>
        ))}
      </div>
    );
  return (
    <>
      <button
        type="button"
        className="akp-lang akp-lang--menu"
        onClick={() => setChoosing(true)}
        disabled={disabled}
        data-testid="akp-lang"
      >
        <AkIcon name="translate" size={20} />
        {lang ? name(lang) : 'Language'}
      </button>
      {choosing && (
        <AkDialog
          title="Language"
          icon="translate"
          onCancel={() => setChoosing(false)}
        >
          <div className="akp-dialog__list">
            {langs.map((l) => (
              <button
                key={l}
                type="button"
                className={`akp-option${l === lang ? ' akp-option--on' : ''}`}
                aria-pressed={l === lang}
                onClick={() => {
                  setChoosing(false);
                  if (l !== lang) onChange(l);
                }}
              >
                <span className="akp-option__mark" aria-hidden="true">
                  {l === lang && <AkIcon name="check" size={22} />}
                </span>
                <span className="akp-option__text">{name(l)}</span>
              </button>
            ))}
          </div>
        </AkDialog>
      )}
    </>
  );
}

// ---------------------------------------------------------------------------
// Check and send
// ---------------------------------------------------------------------------

function CheckAndSend({
  pages,
  errors,
  onGoto,
}: {
  pages: FormViewProps['pages'];
  errors: Record<string, string>;
  onGoto: (index: number) => void;
}) {
  const errorIx = Object.keys(errors);
  const rows = pages.flatMap((p, i) =>
    questions(p.nodes)
      .filter((q) => q.datatype !== 'info')
      .map((q) => ({ q, i })),
  );
  return (
    <div className="akp-review" data-testid="cw-review">
      <h1 className="akp-q-title">Check your answers</h1>
      <p className="akp-review__lead">
        Tap an answer to change it. When it looks right, press <b>Send</b>.
      </p>
      {errorIx.length > 0 && (
        <div className="akp-alert" role="alert">
          <AkIcon name="error" size={24} />
          <span>
            {errorIx.length === 1
              ? '1 answer needs fixing'
              : `${errorIx.length} answers need fixing`}
          </span>
        </div>
      )}
      <ul className="akp-review__list">
        {rows.map(({ q, i }) => {
          const text = answerText(q);
          const bad = errorIx.includes(q.ix);
          return (
            <li key={q.ix}>
              <button
                type="button"
                className={`akp-review__row${bad ? ' akp-review__row--bad' : ''}`}
                onClick={() => onGoto(i)}
              >
                <span className="akp-review__q">{q.caption || 'Question'}</span>
                <span
                  className={`akp-review__a${text ? '' : ' akp-review__a--none'}`}
                >
                  {bad ? errors[q.ix] : text || 'Not answered'}
                </span>
                <AkIcon
                  name="arrow_forward"
                  size={20}
                  className="akp-review__go"
                />
              </button>
            </li>
          );
        })}
      </ul>
      <p className="akp-review__note">
        <AkIcon name="pin" size={18} />
        Sending adds this phone&apos;s location, as the app does.
      </p>
    </div>
  );
}

// ---------------------------------------------------------------------------
// The form
// ---------------------------------------------------------------------------

export function AikiForm(props: FormViewProps) {
  const {
    config,
    context,
    state,
    pages,
    index,
    page,
    label,
    atStart,
    lastPage,
    saving,
    busy,
    banner,
    blocking,
    submitError,
    handlers,
    dispatch,
  } = props;
  const [leaving, setLeaving] = useState(false);
  const person = typeof context.person === 'string' ? context.person : '';
  const total = pages.length;
  const review = state.review;
  const progress = stepProgress(index, total, review);
  const deliver = config.appKind === 'deliver';
  const what = deliver ? 'visit' : 'lesson';
  // Not "saved" while the first answer hasn't been given: there's nothing to save yet.
  const [answered, setAnswered] = useState(false);
  useEffect(() => {
    if (saving > 0) setAnswered(true);
  }, [saving]);

  return (
    <div className="akp akp-form" data-testid="cw-form" data-mode="paged">
      <header className="akp-formhead">
        <div className="akp-formhead__row">
          <button
            type="button"
            className="ak-iconbtn akp-formhead__close"
            onClick={() => setLeaving(true)}
            aria-label={`Leave this ${what}`}
            data-testid="cw-back"
          >
            <AkIcon name="close" size={28} />
          </button>
          <div className="akp-formhead__titles">
            <span className="akp-formhead__title">
              {state.title || config.appName}
            </span>
            {person && (
              <span className="akp-formhead__person">
                <AkIcon name="person" size={16} />
                {person}
              </span>
            )}
          </div>
          <span
            className={`akp-saved${saving > 0 ? ' akp-saved--busy' : ''}`}
            aria-live="polite"
          >
            {saving > 0 ? 'Saving…' : answered ? 'Saved' : ''}
          </span>
        </div>
        <div className="akp-formhead__row akp-formhead__row--step">
          <span className="akp-step" data-testid="akp-step">
            {review ? 'Check and send' : stepText(index, total)}
          </span>
          <LanguageSwitch
            langs={state.langs}
            lang={state.lang}
            disabled={saving > 0 || state.submitting}
            onChange={props.changeLang}
          />
        </div>
        <div
          className="ak-bar akp-formhead__bar"
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={progress}
          aria-label="Progress through the form"
        >
          <span style={{ width: `${progress}%` }} />
        </div>
      </header>

      <h2 ref={props.headingRef} tabIndex={-1} className="ak-sr">
        {review ? 'Check your answers' : stepText(index, total)}
      </h2>

      <div className="akp-formbody">
        {banner && (
          <div className="akp-alert" role="alert" data-testid="cw-form-banner">
            <AkIcon name="error" size={24} />
            <div className="ak-grow">
              <p>{banner.message}</p>
              {banner.retry && (
                <button
                  type="button"
                  onClick={banner.retry}
                  className="akp-textbtn"
                >
                  Try again
                </button>
              )}
              {banner.sessionGone && (
                <button
                  type="button"
                  onClick={props.restart}
                  className="akp-textbtn"
                >
                  Start the {what} again
                </button>
              )}
            </div>
          </div>
        )}
        {blocking.length > 0 && (
          <div className="akp-alert akp-alert--sun">
            <AkIcon name="error" size={24} />
            <p>
              This {what} needs something the web can&apos;t record yet (
              {blocking.map((q) => q.caption).join(', ')}), so it can&apos;t be
              sent from here. Use the CommCare app on a phone for it.
            </p>
          </div>
        )}
        {submitError && (
          <div className="akp-alert" role="alert" data-testid="cw-submit-error">
            <AkIcon name="error" size={24} />
            <p>{submitError}</p>
          </div>
        )}

        {review ? (
          <CheckAndSend
            pages={pages}
            errors={state.errors}
            onGoto={(i) => dispatch({ type: 'goto', index: i })}
          />
        ) : page ? (
          <section className="akp-step-body" key={page.key}>
            {label && (
              <p className="akp-section">
                <AkIcon name="folder" size={18} />
                {label}
              </p>
            )}
            <QuestionSkinContext.Provider value={AIKI_QUESTIONS}>
              <AudioButtonContext.Provider value={ListenButton}>
                <BusyContext.Provider value={saving > 0}>
                  <PageBody page={page} state={state} handlers={handlers} />
                </BusyContext.Provider>
              </AudioButtonContext.Provider>
            </QuestionSkinContext.Provider>
          </section>
        ) : null}
      </div>

      <nav className="akp-actions" aria-label="Form navigation">
        <button
          type="button"
          className="ak-btn ak-btn--ghost akp-actions__back"
          onClick={() =>
            atStart ? setLeaving(true) : dispatch({ type: 'back' })
          }
          disabled={state.submitting}
          data-testid="cw-prev"
        >
          <AkIcon name={atStart ? 'close' : 'arrow_back'} size={24} />
          {atStart ? 'Leave' : 'Back'}
        </button>
        {review ? (
          <button
            type="button"
            className="ak-btn akp-actions__next"
            onClick={() => void props.startSubmit()}
            disabled={state.submitting || blocking.length > 0 || saving > 0}
            data-testid="cw-submit"
          >
            {state.submitting ? 'Sending…' : `Send ${what}`}
            {!state.submitting && <AkIcon name="send" size={22} />}
          </button>
        ) : (
          <button
            type="button"
            className="ak-btn akp-actions__next"
            onClick={() => void props.next()}
            disabled={state.submitting || busy}
            data-testid="cw-next"
          >
            {lastPage ? 'Check answers' : 'Next'}
            <AkIcon name="arrow_forward" size={24} />
          </button>
        )}
      </nav>

      {leaving && (
        <AkDialog
          title={`Leave this ${what}?`}
          icon="error"
          onCancel={() => setLeaving(false)}
          testId="cw-exit-dialog"
        >
          <p className="akp-dialog__body">
            Your answers are not sent yet. If you leave now, they will be lost.
          </p>
          <div className="akp-dialog__buttons">
            <button
              type="button"
              className="ak-btn ak-btn--block"
              onClick={() => setLeaving(false)}
            >
              Keep going
            </button>
            <button
              type="button"
              className="ak-btn ak-btn--ghost ak-btn--block akp-btn--danger"
              onClick={() => {
                setLeaving(false);
                props.exit();
              }}
              data-testid="cw-exit-without-saving"
            >
              Leave without sending
            </button>
          </div>
        </AkDialog>
      )}

      {props.gps && (
        <AkDialog
          title="No location for this visit"
          icon="pin"
          onCancel={props.clearGps}
          testId="cw-gps-prompt"
        >
          <p className="akp-dialog__body">
            {props.gps.reason} Without it, the visit may be marked “location
            missing”. Allow location for this site and try again, or send
            without it.
          </p>
          <div className="akp-dialog__buttons">
            <button
              type="button"
              className="ak-btn ak-btn--block"
              onClick={() => {
                props.clearGps();
                void props.startSubmit();
              }}
            >
              <AkIcon name="my_location" size={22} />
              Try again
            </button>
            <button
              type="button"
              className="ak-btn ak-btn--ghost ak-btn--block"
              onClick={props.submitWithoutLocation}
            >
              Send without location
            </button>
          </div>
        </AkDialog>
      )}
    </div>
  );
}
