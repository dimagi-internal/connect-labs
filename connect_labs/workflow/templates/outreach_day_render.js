/* labs-screen
{
  "forms": {
    "record": "http://openrosa.org/formdesigner/form-features-outreach"
  },
  "case_types": ["outreach_day", "outreach_person"],
  "reads": ["restore"]
}
*/

// Outreach day (workflow/templates/outreach_day.py). The block above is what labs lets this
// screen use of CommCare HQ. The form decides which answers are right: the screen sends what
// was typed to `check` and shows what comes back, and `submit` checks it all again.

const FORM = 'http://openrosa.org/formdesigner/form-features-outreach';
const VACCINES = { bcg: 'BCG', opv: 'Polio (OPV)', mmr: 'MMR', hpv: 'HPV' };
/** A photo is made smaller before it is sent: its longest side, in pixels. */
const PHOTO_SIDE = 1024;

const CSS = `
.od { max-width: 640px; margin: 0 auto; padding: 16px 16px 48px; color: #17261f; font-size: 16px; line-height: 1.45; }
.od h1 { font-size: 26px; font-weight: 700; margin: 0; }
.od h2 { font-size: 18px; font-weight: 600; margin: 0; }
.od .top { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; margin-bottom: 20px; }
.od .muted { color: #56665e; font-size: 14px; }
.od button { font: inherit; cursor: pointer; }
.od .main { background: #14603f; color: #fff; border: 0; border-radius: 8px; padding: 11px 18px; font-weight: 600; }
.od .main:disabled { opacity: 0.55; cursor: default; }
.od .plain { background: #fff; color: #14603f; border: 1px solid #9db5a9; border-radius: 8px; padding: 10px 16px; font-weight: 600; }
.od .link { background: none; border: 0; padding: 6px 0; color: #14603f; text-decoration: underline; }
.od .sums { display: flex; gap: 28px; margin-bottom: 20px; }
.od .sums b { display: block; font-size: 24px; font-variant-numeric: tabular-nums; }
.od input[type='text'], .od input[type='number'], .od input[type='date'], .od input[type='search'], .od select {
  width: 100%; font: inherit; font-size: 16px; padding: 10px 12px; border: 1px solid #8a9a92; border-radius: 8px; background: #fff; color: inherit; }
.od :focus-visible { outline: 3px solid #e8a33d; outline-offset: 2px; }
.od .day { display: block; width: 100%; text-align: left; background: #fff; border: 0; border-top: 1px solid #d5dfd9; padding: 14px 4px; }
.od .day:hover { background: #f2f7f4; }
.od .day span { display: flex; justify-content: space-between; gap: 12px; }
.od .field { margin-bottom: 4px; }
.od .find { margin-bottom: 18px; }
.od .field > label, .od legend { display: block; font-weight: 600; margin-bottom: 6px; padding: 0; }
.od fieldset { border: 0; margin: 0 0 4px; padding: 0; min-width: 0; }
.od .person { border: 1px solid #c6d3cc; border-radius: 10px; padding: 16px; margin-bottom: 14px; background: #fff; }
.od .choice { display: inline-flex; align-items: center; gap: 8px; border: 1px solid #8a9a92; border-radius: 8px; padding: 9px 12px; margin: 0 8px 8px 0; cursor: pointer; }
.od .choice.on { background: #e3f0e9; border-color: #14603f; }
.od .wrong { color: #a4262c; font-size: 14px; line-height: 20px; min-height: 20px; margin-top: 4px; }
.od .note { border-radius: 8px; padding: 12px 14px; margin-bottom: 18px; background: #e3f0e9; }
.od .note.bad { background: #fbe9e9; color: #7d1c21; }
.od .photo { width: 96px; height: 96px; object-fit: cover; border-radius: 8px; display: block; margin-bottom: 8px; }
.od input[type='file']::file-selector-button { font: inherit; background: #fff; color: #14603f; border: 1px solid #9db5a9; border-radius: 8px; padding: 8px 14px; margin-right: 12px; cursor: pointer; }
.od .note a { text-decoration: underline; font-weight: 600; }
.od .row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
`;

function today() {
  const d = new Date();
  const two = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`;
}

function shownDay(value) {
  const [y, m, d] = String(value || '')
    .split('-')
    .map(Number);
  if (!y || !m || !d) return value || 'No date';
  return new Date(y, m - 1, d).toLocaleDateString(undefined, {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  });
}

const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const number = (v) => Number(v) || 0;

/** Calls one of labs' routes for screens. Throws `{code, message}`. */
function hq(opportunity) {
  return async (route, body) => {
    let answer = null;
    let response;
    try {
      response = await fetch(
        `/connect-web/api/opportunities/${opportunity}/deliver/direct/${route}/`,
        {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify(body || {}),
        },
      );
      answer = await response.json();
    } catch (e) {
      throw {
        code: 'NO_ANSWER',
        message: (e && e.message) || 'No answer from labs.',
      };
    }
    if (!response.ok) {
      throw (
        (answer && answer.error) || {
          code: 'FAILED',
          message: 'Something went wrong. Try again.',
        }
      );
    }
    return answer;
  };
}

/** A chosen photo as a smaller JPEG: `{name, data (base64), url}`. */
async function smaller(file) {
  const picture = await createImageBitmap(file);
  const scale = Math.min(
    1,
    PHOTO_SIDE / Math.max(picture.width, picture.height),
  );
  const canvas = document.createElement('canvas');
  canvas.width = Math.round(picture.width * scale);
  canvas.height = Math.round(picture.height * scale);
  canvas.getContext('2d').drawImage(picture, 0, 0, canvas.width, canvas.height);
  const url = canvas.toDataURL('image/jpeg', 0.8);
  return { url, data: url.split(',')[1] };
}

let made = 0;
const newPerson = () => ({
  key: ++made,
  name: '',
  age: '',
  vaccines: [],
  photo: null,
});

/** What was typed, as the form's answers and files. */
function toSend(day) {
  const files = {};
  const person = day.people.map((p) => {
    const out = {
      name: p.name.trim(),
      age: p.age === '' ? '' : Number(p.age),
      vaccines: p.vaccines,
    };
    if (p.photo) {
      const name = `person-${p.key}.jpg`;
      files[name] = p.photo.data;
      out.photo = { file: name };
    }
    return out;
  });
  return { answers: { clinic: day.clinic, day: day.day, person }, files };
}

/** What is wrong with an answer. Its line is always there: a message that pushed the page down as
    a field is left would move the button being pressed from under the pointer. */
function Wrong({ id, text }) {
  return (
    <div className="wrong" id={id}>
      {text || ''}
    </div>
  );
}

function Problem({ error }) {
  return (
    <div className="note bad" role="alert">
      {error.message}
      {error.code === 'NO_WORKER' ? (
        <div>
          <a href="/connect-web/workers/">Pick a worker in Connect Web</a>, then
          come back to this page.
        </div>
      ) : null}
    </div>
  );
}

function Days({ days, people, onOpen, onNew, notice }) {
  const [find, setFind] = React.useState('');
  const wanted = find.trim().toLowerCase();
  const shown = days.filter((d) => {
    const names = people
      .filter((p) => p.day === d.case_id)
      .map((p) => p.case_name);
    return [d.case_name, d.properties.clinic_name, ...names]
      .join(' ')
      .toLowerCase()
      .includes(wanted);
  });
  const sum = (key) =>
    shown.reduce((total, d) => total + number(d.properties[key]), 0);
  return (
    <div>
      <div className="top">
        <h1>Outreach days</h1>
        <button type="button" className="main" onClick={onNew}>
          Record a day
        </button>
      </div>
      {notice ? (
        <div className="note" role="status">
          {notice}
        </div>
      ) : null}
      {days.length === 0 ? (
        <p className="muted">
          No outreach days yet. The first one you record shows here.
        </p>
      ) : (
        <div>
          <div className="sums">
            <div>
              <b>{shown.length}</b>
              <span className="muted">
                {shown.length === 1 ? 'day' : 'days'}
              </span>
            </div>
            <div>
              <b>{sum('people')}</b>
              <span className="muted">people</span>
            </div>
            <div>
              <b>{sum('doses')}</b>
              <span className="muted">doses</span>
            </div>
          </div>
          <div className="field find">
            <label htmlFor="od-find">Find a clinic or person</label>
            <input
              id="od-find"
              type="search"
              value={find}
              onChange={(e) => setFind(e.target.value)}
            />
          </div>
          {shown.map((d) => (
            <button
              type="button"
              className="day"
              key={d.case_id}
              onClick={() => onOpen(d.case_id)}
            >
              <span>
                <b>{d.properties.clinic_name || d.case_name}</b>
                <span className="muted">{shownDay(d.properties.day)}</span>
              </span>
              <span className="muted">
                {count(number(d.properties.people), 'person', 'people')},{' '}
                {count(number(d.properties.doses), 'dose', 'doses')}
              </span>
            </button>
          ))}
          {shown.length === 0 ? (
            <p className="muted">Nothing matches “{find}”.</p>
          ) : null}
        </div>
      )}
    </div>
  );
}

function Day({ day, people, onBack }) {
  return (
    <div>
      <button type="button" className="link" onClick={onBack}>
        All outreach days
      </button>
      <div className="top">
        <div>
          <h1>{day.properties.clinic_name || day.case_name}</h1>
          <div className="muted">
            {shownDay(day.properties.day)},{' '}
            {count(number(day.properties.doses), 'dose', 'doses')}
          </div>
        </div>
      </div>
      {people.map((p) => (
        <div className="person" key={p.case_id}>
          <div className="row">
            <h2>{p.case_name}</h2>
            <span className="muted">Age {p.properties.age}</span>
          </div>
          <div>
            {String(p.properties.vaccines || '')
              .split(' ')
              .filter(Boolean)
              .map((v) => VACCINES[v] || v)
              .join(', ')}
          </div>
          {p.properties.photo_name ? (
            <div className="muted">Photo saved with the form</div>
          ) : null}
        </div>
      ))}
      {people.length === 0 ? (
        <p className="muted">Nobody was recorded for this day.</p>
      ) : null}
    </div>
  );
}

function Person({ person, n, vaccines, wrong, onChange, onLeave, onRemove }) {
  const id = `od-person-${person.key}`;
  const [reading, setReading] = React.useState('');
  const set = (patch) => onChange({ ...person, ...patch });
  const choose = async (file) => {
    if (!file) return;
    setReading('Preparing the photo…');
    try {
      const photo = await smaller(file);
      onChange((p) => ({ ...p, photo }));
      setReading('');
    } catch (e) {
      setReading("This photo can't be read. Choose a JPEG or PNG.");
    }
  };
  return (
    <div className="person" role="group" aria-label={`Person ${n}`}>
      <div className="row">
        <h2>Person {n}</h2>
        <button type="button" className="link" onClick={onRemove}>
          Remove<span className="sr-only"> person {n}</span>
        </button>
      </div>
      <div className="field">
        <label htmlFor={`${id}-name`}>Name</label>
        <input
          id={`${id}-name`}
          type="text"
          autoComplete="off"
          value={person.name}
          aria-invalid={!!wrong('name')}
          aria-describedby={`${id}-name-wrong`}
          onChange={(e) => set({ name: e.target.value })}
          onBlur={() => onLeave('name')}
        />
        <Wrong id={`${id}-name-wrong`} text={wrong('name')} />
      </div>
      <div className="field">
        <label htmlFor={`${id}-age`}>Age in years</label>
        <input
          id={`${id}-age`}
          type="number"
          inputMode="numeric"
          step="1"
          value={person.age}
          aria-invalid={!!wrong('age')}
          aria-describedby={`${id}-age-wrong`}
          onChange={(e) => set({ age: e.target.value })}
          onBlur={() => onLeave('age')}
        />
        <Wrong id={`${id}-age-wrong`} text={wrong('age')} />
      </div>
      <fieldset>
        <legend>Vaccines given</legend>
        {vaccines.map((v) => {
          const on = person.vaccines.includes(v.value);
          return (
            <label className={on ? 'choice on' : 'choice'} key={v.value}>
              <input
                type="checkbox"
                checked={on}
                onChange={() => {
                  set({
                    vaccines: vaccines
                      .map((o) => o.value)
                      .filter((o) =>
                        o === v.value ? !on : person.vaccines.includes(o),
                      ),
                  });
                  onLeave('vaccines');
                }}
              />
              {VACCINES[v.value] || v.label}
            </label>
          );
        })}
        <Wrong text={wrong('vaccines')} />
      </fieldset>
      <div>
        <label
          htmlFor={`${id}-photo`}
          style={{ display: 'block', fontWeight: 600, marginBottom: 6 }}
        >
          Photo (optional)
        </label>
        {person.photo ? (
          <div>
            <img className="photo" src={person.photo.url} alt={`Person ${n}`} />
            <button
              type="button"
              className="link"
              onClick={() => set({ photo: null })}
            >
              Remove photo
            </button>
          </div>
        ) : (
          <input
            id={`${id}-photo`}
            type="file"
            accept="image/jpeg,image/png"
            onChange={(e) => choose(e.target.files && e.target.files[0])}
          />
        )}
        {reading ? (
          <div className="muted" role="status">
            {reading}
          </div>
        ) : null}
        <Wrong text={wrong('photo')} />
      </div>
    </div>
  );
}

function Record({ call, form, onSaved, onBack }) {
  const [day, setDay] = React.useState(() => ({
    clinic: '',
    day: today(),
    people: [newPerson()],
  }));
  const [seen, setSeen] = React.useState({});
  const [all, setAll] = React.useState(false);
  const [checked, setChecked] = React.useState({
    choices: {},
    errors: {},
    day: null,
  });
  const [saving, setSaving] = React.useState(false);
  const [problem, setProblem] = React.useState(null);
  const latest = React.useRef(0);
  const sending = React.useRef(false); // set at once: a second press must not save twice

  const given = (answers) => ({
    form: FORM,
    contract: form.contract,
    answers,
    tz_offset_minutes: -new Date().getTimezoneOffset(),
  });

  // Ask the form about the answers a moment after the last change. Only the newest reply counts.
  React.useEffect(() => {
    const mine = ++latest.current;
    const wait = setTimeout(async () => {
      try {
        const got = await call('check', given(toSend(day).answers));
        if (mine === latest.current) {
          setChecked({ ...got, day });
          setProblem((p) => (p && p.checking ? null : p));
        }
      } catch (e) {
        if (mine === latest.current) setProblem({ ...e, checking: true });
      }
    }, 350);
    return () => clearTimeout(wait);
  }, [day]);

  const leave = (where) => setSeen((s) => ({ ...s, [where]: true }));
  const clinics = checked.choices.clinic || [];
  const vaccines =
    (
      (
        form.questions.find((q) => q.id === 'person') || { questions: [] }
      ).questions.find((q) => q.id === 'vaccines') || {}
    ).options || [];
  // A message shows once its field was left, and only while the answer it is about still stands.
  const wrong = (field) =>
    (all || seen[field]) && checked.day && checked.day[field] === day[field]
      ? checked.errors[field]
      : '';
  const wrongOf = (person, i) => (field) => {
    const then = checked.day && checked.day.people[i];
    return (all || seen[`${person.key}.${field}`]) &&
      then &&
      then.key === person.key &&
      then[field] === person[field]
      ? checked.errors[`person[${i}].${field}`]
      : '';
  };
  const change = (key, next) =>
    setDay((d) => ({
      ...d,
      people: d.people.map((p) =>
        p.key === key ? (typeof next === 'function' ? next(p) : next) : p,
      ),
    }));

  const save = async () => {
    if (sending.current) return;
    sending.current = true;
    setAll(true);
    setSaving(true);
    setProblem(null);
    latest.current += 1; // a check still on its way must not overwrite what the save says
    try {
      const { answers, files } = toSend(day);
      const got = await call('submit', { ...given(answers), files });
      if (got.submitted) {
        const name =
          (clinics.find((c) => c.value === day.clinic) || {}).label ||
          'The day';
        onSaved(`Saved: ${name}, ${shownDay(day.day)}.`);
        return;
      }
      setChecked((c) => ({ ...c, errors: got.errors || {}, day }));
      setProblem({ message: got.message || 'Not saved.' });
    } catch (e) {
      setProblem(e);
    }
    sending.current = false;
    setSaving(false);
  };

  return (
    <div>
      <button type="button" className="link" onClick={onBack}>
        All outreach days
      </button>
      <div className="top">
        <h1>Record a day</h1>
      </div>
      <div className="field">
        <label htmlFor="od-clinic">Clinic</label>
        <select
          id="od-clinic"
          value={day.clinic}
          aria-invalid={!!wrong('clinic')}
          onChange={(e) => setDay({ ...day, clinic: e.target.value })}
          onBlur={() => leave('clinic')}
        >
          <option value="">Choose a clinic</option>
          {clinics.map((c) => (
            <option key={c.value} value={c.value}>
              {c.label}
            </option>
          ))}
        </select>
        <Wrong text={wrong('clinic')} />
      </div>
      <div className="field">
        <label htmlFor="od-day">Day</label>
        <input
          id="od-day"
          type="date"
          value={day.day}
          aria-invalid={!!wrong('day')}
          onChange={(e) => {
            setDay({ ...day, day: e.target.value });
            leave('day');
          }}
        />
        <Wrong text={wrong('day')} />
      </div>
      {day.people.map((p, i) => (
        <Person
          key={p.key}
          n={i + 1}
          person={p}
          vaccines={vaccines}
          wrong={wrongOf(p, i)}
          onChange={(next) => change(p.key, next)}
          onLeave={(field) => leave(`${p.key}.${field}`)}
          onRemove={() =>
            setDay((d) => ({
              ...d,
              people: d.people.filter((o) => o.key !== p.key),
            }))
          }
        />
      ))}
      <button
        type="button"
        className="plain"
        onClick={() =>
          setDay((d) => ({ ...d, people: [...d.people, newPerson()] }))
        }
      >
        Add a person
      </button>
      <div style={{ marginTop: 24 }}>
        {problem ? <Problem error={problem} /> : null}
        <button type="button" className="main" disabled={saving} onClick={save}>
          {saving
            ? 'Saving…'
            : `Save day with ${count(day.people.length, 'person', 'people')}`}
        </button>
      </div>
    </div>
  );
}

function WorkflowUI({ scope, definition }) {
  const s = scope || {};
  const opportunity =
    (s.opportunity && s.opportunity.id) ||
    (definition && definition.opportunity_id) ||
    null;
  const call = React.useMemo(() => hq(opportunity), [opportunity]);
  const [state, setState] = React.useState({ loading: true });
  const [view, setView] = React.useState({ name: 'days' });

  const read = async () => {
    const { cases } = await call('cases');
    const people = cases
      .filter((c) => c.case_type === 'outreach_person')
      .map((c) => ({ ...c, day: ((c.index || {}).parent || {}).case_id }));
    const days = cases
      .filter((c) => c.case_type === 'outreach_day')
      .sort((a, b) =>
        String(b.properties.day).localeCompare(String(a.properties.day)),
      );
    return { days, people };
  };

  React.useEffect(() => {
    if (!opportunity) {
      setState({ error: { message: 'Open this page in an opportunity.' } });
      return;
    }
    (async () => {
      try {
        const project = await call('project');
        if (!project.ready) {
          const why = [project.forms, project.reads, project.queries]
            .flatMap((group) => Object.values(group))
            .filter((t) => !t.ok)
            .map((t) => t.problem);
          setState({
            error: {
              message: `This opportunity can't use this page. ${why.join(' ')}`,
            },
          });
          return;
        }
        const [form, found] = await Promise.all([
          call('contract', { form: FORM }),
          read(),
        ]);
        setState({ form, ...found });
      } catch (error) {
        setState({ error });
      }
    })();
  }, [opportunity]);

  const saved = async (notice) => {
    // The save is done: a failed read after it must not look like a failed save.
    try {
      const found = await read();
      setState((old) => ({ ...old, ...found }));
      setView({ name: 'days', notice });
    } catch (e) {
      setView({
        name: 'days',
        notice: `${notice} The list below couldn't be refreshed; reload the page.`,
      });
    }
  };

  let body;
  if (state.error) body = <Problem error={state.error} />;
  else if (state.loading)
    body = <p className="muted">Reading your cases from CommCare…</p>;
  else if (view.name === 'record') {
    body = (
      <Record
        call={call}
        form={state.form}
        onSaved={saved}
        onBack={() => setView({ name: 'days' })}
      />
    );
  } else if (view.name === 'day') {
    body = (
      <Day
        day={state.days.find((d) => d.case_id === view.id)}
        people={state.people.filter((p) => p.day === view.id)}
        onBack={() => setView({ name: 'days' })}
      />
    );
  } else {
    body = (
      <Days
        days={state.days}
        people={state.people}
        notice={view.notice}
        onOpen={(id) => setView({ name: 'day', id })}
        onNew={() => setView({ name: 'record' })}
      />
    );
  }
  return (
    <div className="od">
      <style>{CSS}</style>
      {body}
    </div>
  );
}
