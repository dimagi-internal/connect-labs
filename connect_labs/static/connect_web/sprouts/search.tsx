/** The Child Records search form (home and Child Records): it opens Child Records with the search in the URL. */
import React, { useEffect, useState } from 'react';

import { recordsUrl } from './client';
import {
  type Baby,
  EMPTY_SEARCH,
  type Search,
  distinct,
  searchToQuery,
} from './model';
import { Field } from './shell';

/** The search form (home and Child Records): it opens Child Records with the search in the URL. */
export function SearchForm({
  initial,
  babies,
  opp,
  onClear,
}: {
  initial: Search;
  babies: Baby[] | null;
  opp: string | null;
  onClear?: () => void;
}) {
  const [draft, setDraft] = useState<Search>(initial);
  useEffect(() => setDraft(initial), [initial]);
  const set = (patch: Partial<Search>) => setDraft((d) => ({ ...d, ...patch }));
  const counties = distinct((babies || []).map((b) => b.county));
  const facilities = distinct((babies || []).map((b) => b.facility));
  return (
    <form
      className="sp-searchcard"
      onSubmit={(e) => {
        e.preventDefault();
        window.location.assign(recordsUrl(opp, searchToQuery(draft)));
      }}
    >
      <div className="sp-search-actions">
        <button
          type="button"
          className="sp-btn sp-btn-outline"
          onClick={() => {
            setDraft(EMPTY_SEARCH);
            onClear?.();
          }}
        >
          Clear
        </button>
        <button
          type="submit"
          className="sp-btn sp-btn-primary"
          data-testid="sp-search"
        >
          Search
        </button>
      </div>
      <Field
        label="Child Name"
        help="First or last name; part of a name is enough."
        shade
      >
        <input
          name="name"
          value={draft.name}
          onChange={(e) => set({ name: e.target.value })}
        />
      </Field>
      <Field label="PID">
        <input
          name="pid"
          value={draft.pid}
          onChange={(e) => set({ pid: e.target.value })}
        />
      </Field>
      <Field label="Date of Birth" shade>
        <input
          type="date"
          name="dob"
          value={draft.dob}
          onChange={(e) => set({ dob: e.target.value })}
        />
      </Field>
      <Field label="Mother’s Name">
        <input
          name="mother"
          value={draft.mother}
          onChange={(e) => set({ mother: e.target.value })}
        />
      </Field>
      <Field
        label="Phone Number"
        help="The mother's phone number; digits only is fine."
        shade
      >
        <input
          name="phone"
          value={draft.phone}
          onChange={(e) => set({ phone: e.target.value })}
        />
      </Field>
      <Field label="County">
        <select
          name="county"
          value={draft.county}
          onChange={(e) => set({ county: e.target.value })}
        >
          <option value="" />
          {counties.map((c) => (
            <option key={c}>{c}</option>
          ))}
        </select>
      </Field>
      <Field label="Birth Facility" shade>
        <select
          name="facility"
          value={draft.facility}
          onChange={(e) => set({ facility: e.target.value })}
        >
          <option value="" />
          {facilities.map((c) => (
            <option key={c}>{c}</option>
          ))}
        </select>
      </Field>
      <Field label="Open Follow-Up">
        <label className="sp-check">
          <input
            type="checkbox"
            checked={draft.openOnly}
            onChange={(e) => set({ openOnly: e.target.checked })}
          />
          Only children with an open follow-up
        </label>
      </Field>
    </form>
  );
}
