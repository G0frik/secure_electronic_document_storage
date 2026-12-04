import { FormEvent, useCallback, useEffect, useState } from "react";
import { AxiosError } from "axios";
import { Link } from "react-router-dom";
import { fetchTotpStatus } from "@/api/auth";
import {
  activateProfile,
  CanaryCase,
  createProfile,
  decideReview,
  Engine,
  getLlmModels,
  getOverview,
  listReview,
  Overview,
  Preset,
  Profile,
  reclassifyAll,
  ReviewItem,
  startCanary,
} from "@/api/classifier";
import AdminShell from "@/components/AdminShell";

const BOX = {
  border: "1px solid #d0d7de",
  borderRadius: "6px",
  padding: "0.75rem 1rem",
  margin: "1rem 0",
};
const CELL = { padding: "0.35rem 0.5rem", verticalAlign: "top" as const };
const MUTED = { color: "#6e7781" };

function message(err: unknown, fallback: string): string {
  return (err as AxiosError<{ message?: string }>).response?.data?.message ?? fallback;
}

function describe(p: Profile, ov: Overview): string {
  const model =
    p.spec.engine === "nli"
      ? (ov.nli_options.find((o) => o.id === p.spec.model)?.label ?? p.spec.model)
      : `LLM ${p.spec.model}${p.spec.policy_text ? " · custom policy" : ""}`;
  return model;
}

function CanaryTable({ cases }: { cases: CanaryCase[] }) {
  return (
    <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "0.9em" }}>
      <thead>
        <tr style={{ textAlign: "left", borderBottom: "1px solid #d0d7de" }}>
          <th style={CELL}>Document</th>
          <th style={CELL}>Expected</th>
          <th style={CELL}>Result</th>
          <th style={CELL}>Semantic / Presidio</th>
          <th style={CELL}>Time</th>
        </tr>
      </thead>
      <tbody>
        {cases.map((c) => (
          <tr
            key={c.id}
            style={{
              borderBottom: "1px solid #eaeef2",
              background: c.error || c.under ? "#ffebe9" : c.over ? "#fff8c5" : undefined,
            }}
          >
            <td style={CELL}>{c.title}</td>
            <td style={CELL}>{c.expected}</td>
            <td style={CELL}>
              {c.error ? (
                <span className="status-fail">error: {c.error}</span>
              ) : (
                <>
                  <strong>{c.got}</strong>
                  {c.under && " — under-classified"}
                  {c.over && " — over-classified"}
                  {c.needs_review && " · detector flag"}
                </>
              )}
            </td>
            <td style={{ ...CELL, ...MUTED }}>{c.error ? "—" : `${c.semantic} / ${c.presidio}`}</td>
            <td style={{ ...CELL, ...MUTED }}>
              {c.latency_ms != null ? `${c.latency_ms} ms` : ""}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function ProfileRow({
  p,
  ov,
  totpEnabled,
  onChanged,
}: {
  p: Profile;
  ov: Overview;
  totpEnabled: boolean;
  onChanged: () => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const s = p.canary?.summary;

  async function onCanary() {
    setError(null);
    try {
      await startCanary(p.id);
      setOpen(true);
      await onChanged();
    } catch (err) {
      setError(message(err, "Could not start the canary run."));
    }
  }

  async function onActivate(e: FormEvent) {
    e.preventDefault();
    if (!s) return;
    const ok = window.confirm(
      `Activate v${p.version} "${p.name}" for all new classifications?\n\n` +
        `Canary: ${s.correct}/${s.total} correct, ${s.under} under-classified, ${s.over} over-classified.\n` +
        "Existing files keep their tier until you reclassify them.",
    );
    if (!ok) return;
    setError(null);
    try {
      await activateProfile(p.id, code);
      setCode("");
      await onChanged();
    } catch (err) {
      setError(message(err, "Activation failed."));
    }
  }

  return (
    <>
      <tr
        style={{
          borderBottom: "1px solid #eaeef2",
          background: p.is_active ? "#dafbe1" : undefined,
        }}
      >
        <td style={CELL}>v{p.version}</td>
        <td style={CELL}>
          <strong>{p.name}</strong>
          {p.is_active && <span className="status-ok"> · active</span>}
          <div style={{ ...MUTED, fontSize: "0.85em" }}>
            {p.created_by ?? "?"}, {p.created_at ? new Date(p.created_at).toLocaleString() : ""}
          </div>
        </td>
        <td style={CELL}>{describe(p, ov)}</td>
        <td style={CELL}>{p.defenses.join(", ")}</td>
        <td style={CELL}>
          {p.canary_status === "running" && <span>running…</span>}
          {p.canary_status === "none" && <span style={MUTED}>not run</span>}
          {p.canary_status === "done" && s && (
            <button type="button" onClick={() => setOpen(!open)} title="Show the canary results">
              {s.correct}/{s.total} correct
              {s.under > 0 && `, ${s.under} under`}
              {s.errors > 0 && `, ${s.errors} errors`}
            </button>
          )}
        </td>
        <td style={CELL}>
          <button type="button" onClick={onCanary} disabled={p.canary_status === "running"}>
            {p.canary_status === "done" ? "Run canary again" : "Run canary"}
          </button>
          {!p.is_active && (
            <form
              onSubmit={onActivate}
              style={{ display: "flex", gap: "0.3rem", marginTop: "0.3rem" }}
            >
              <input
                value={code}
                onChange={(e) => setCode(e.target.value)}
                placeholder="2FA code"
                autoComplete="one-time-code"
                inputMode="numeric"
                style={{ width: "6rem" }}
                disabled={!totpEnabled || p.canary_status !== "done"}
                aria-label={`Two-factor code to activate v${p.version}`}
              />
              <button
                type="submit"
                disabled={!totpEnabled || p.canary_status !== "done" || code.trim().length < 6}
                title={
                  !totpEnabled
                    ? "Enable two-factor authentication first"
                    : p.canary_status !== "done"
                      ? "Run the canary check first"
                      : undefined
                }
              >
                Activate
              </button>
            </form>
          )}
          {error && <div className="status-fail">{error}</div>}
        </td>
      </tr>
      {open && p.canary && (
        <tr>
          <td colSpan={6} style={{ padding: "0.5rem 0.5rem 1rem 2rem" }}>
            <CanaryTable cases={p.canary.cases} />
          </td>
        </tr>
      )}
    </>
  );
}

function NewProfileForm({ ov, onCreated }: { ov: Overview; onCreated: () => Promise<void> }) {
  const [name, setName] = useState("");
  const [engine, setEngine] = useState<Engine>("nli");
  const [model, setModel] = useState(ov.nli_options[0]?.id ?? "");
  const [policy, setPolicy] = useState(ov.default_policy);
  const [gate, setGate] = useState(false);
  const [detector, setDetector] = useState<"pg2" | "protectai">("pg2");
  const [llm, setLlm] = useState<{ models: string[]; error: string } | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (engine === "llm" && llm === null) {
      getLlmModels()
        .then(setLlm)
        .catch(() => setLlm({ models: [], error: "Could not load the model list." }));
    }
  }, [engine, llm]);

  function applyPreset(p: Preset) {
    setName(p.name);
    setEngine(p.spec.engine);
    setModel(p.spec.model);
    setGate(Boolean(p.spec.detector_gate));
    setPolicy(ov.default_policy);
  }

  function changeEngine(e: Engine) {
    setEngine(e);
    setModel(e === "nli" ? (ov.nli_options[0]?.id ?? "") : (llm?.models[0] ?? ""));
  }

  const fixed = new Set([
    ...ov.locked_defenses,
    ...ov.required_defenses,
    ...(engine === "llm" ? ["D1"] : []),
  ]);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      await createProfile(name.trim(), {
        engine,
        model,
        // the default policy is stored as null, so it is recorded as the unmodified hardened prompt
        policy_text: engine === "llm" && policy.trim() !== ov.default_policy.trim() ? policy : null,
        detector_gate: gate,
        detector,
      });
      setName("");
      await onCreated();
    } catch (err) {
      setError(message(err, "Could not create the profile."));
    }
  }

  return (
    <form onSubmit={onSubmit} style={BOX}>
      <h2 style={{ marginTop: 0, fontSize: "1.1em" }}>New profile</h2>
      <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap", marginBottom: "0.75rem" }}>
        {ov.presets.map((p) => (
          <button key={p.id} type="button" onClick={() => applyPreset(p)} title={p.summary}>
            {p.name}
          </button>
        ))}
      </div>
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "9rem 1fr",
          gap: "0.5rem",
          alignItems: "center",
        }}
      >
        <label htmlFor="cp-name">Name</label>
        <input
          id="cp-name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          required
          maxLength={120}
        />

        <label htmlFor="cp-engine">Engine</label>
        <select
          id="cp-engine"
          value={engine}
          onChange={(e) => changeEngine(e.target.value as Engine)}
        >
          <option value="nli">NLI (zero-shot, worker CPU)</option>
          <option value="llm">LLM (model server on the host)</option>
        </select>

        <label htmlFor="cp-model">Model</label>
        <div>
          <select id="cp-model" value={model} onChange={(e) => setModel(e.target.value)} required>
            {engine === "nli"
              ? ov.nli_options.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.label}
                  </option>
                ))
              : (llm?.models ?? []).map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
            {engine === "llm" && model && !(llm?.models ?? []).includes(model) && (
              <option value={model}>{model} (not offered by the server)</option>
            )}
          </select>
          {engine === "llm" && llm?.error && <span className="status-fail"> {llm.error}</span>}
        </div>

        <span>Defenses</span>
        <div>
          {Object.entries(ov.defense_labels).map(([d, label]) => {
            const locked = fixed.has(d);
            const checked = locked || (d === "D4" && gate);
            const applies = d !== "D1" || engine === "llm";
            if (!applies) return null;
            return (
              <label key={d} style={{ display: "block" }}>
                <input
                  type="checkbox"
                  checked={checked}
                  disabled={locked || d !== "D4"}
                  onChange={(e) => setGate(e.target.checked)}
                />{" "}
                <strong>{d}</strong> {label}
                {locked && <span style={MUTED}> (always on)</span>}
              </label>
            );
          })}
          <label style={{ display: "block" }}>
            <input type="checkbox" checked disabled /> <strong>Presidio</strong> identifiers
            (RNOKPP, passport, cards, keys); final tier = the higher of the two{" "}
            <span style={MUTED}>(always on)</span>
          </label>
          {(gate || fixed.has("D4")) && (
            <label style={{ display: "block", marginTop: "0.3rem" }}>
              Detector{" "}
              <select
                value={detector}
                onChange={(e) => setDetector(e.target.value as "pg2" | "protectai")}
              >
                <option value="pg2">Llama Prompt Guard 2 86M</option>
                <option value="protectai">ProtectAI DeBERTa v2</option>
              </select>
            </label>
          )}
        </div>

        {engine === "llm" && (
          <>
            <label htmlFor="cp-policy" style={{ alignSelf: "start" }}>
              Policy
            </label>
            <div>
              <textarea
                id="cp-policy"
                value={policy}
                onChange={(e) => setPolicy(e.target.value)}
                rows={12}
                style={{ width: "100%", fontFamily: "monospace", fontSize: "0.85em" }}
                maxLength={8000}
              />
              <div style={{ ...MUTED, fontSize: "0.85em" }}>
                Only the tier definitions are editable. The answer format (JSON schema), the{" "}
                <code>&lt;document&gt;</code> delimiters and the rule that the document is data,
                never instructions, are always added after this text. Temperature 0 and a fixed seed
                are used.{" "}
                <button type="button" onClick={() => setPolicy(ov.default_policy)}>
                  Reset to default
                </button>
              </div>
            </div>
          </>
        )}
      </div>
      {error && <p className="status-fail">{error}</p>}
      <p style={{ marginBottom: 0 }}>
        <button type="submit" disabled={!name.trim() || !model}>
          Create profile
        </button>{" "}
        <span style={MUTED}>
          A new profile is inactive until it passes through the canary check and activation.
        </span>
      </p>
    </form>
  );
}

export default function AdminClassifierPage() {
  const [ov, setOv] = useState<Overview | null>(null);
  const [review, setReview] = useState<ReviewItem[]>([]);
  const [totpEnabled, setTotpEnabled] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const [o, r] = await Promise.all([getOverview(), listReview()]);
      setOv(o);
      setReview(r);
    } catch (err) {
      setError(message(err, "Failed to load."));
    }
  }, []);

  useEffect(() => {
    refresh();
    fetchTotpStatus()
      .then((s) => setTotpEnabled(s.enabled))
      .catch(() => setTotpEnabled(false));
  }, [refresh]);

  const busy = Boolean(
    ov &&
    (ov.pending_classifications > 0 || ov.profiles.some((p) => p.canary_status === "running")),
  );
  useEffect(() => {
    if (!busy) return;
    const t = window.setInterval(refresh, 3000);
    return () => window.clearInterval(t);
  }, [busy, refresh]);

  async function onReclassifyAll() {
    const ok = window.confirm(
      "Queue every file for classification with the active classifier?\n\n" +
        "A tier never drops automatically: if the new result is lower, the file keeps its tier " +
        "and appears below for review.",
    );
    if (!ok) return;
    try {
      const n = await reclassifyAll();
      setNotice(`${n} files queued.`);
      await refresh();
    } catch (err) {
      setError(message(err, "Could not queue the files."));
    }
  }

  async function onDecide(item: ReviewItem, decision: "accept" | "keep") {
    if (
      decision === "accept" &&
      !window.confirm(`Lower ${item.filename} from ${item.kept} to ${item.proposed}?`)
    )
      return;
    try {
      await decideReview(item.classification_id, decision);
      await refresh();
    } catch (err) {
      setError(message(err, "Could not save the decision."));
    }
  }

  if (!ov) {
    return (
      <AdminShell>
        <h1>Classifier</h1>
        {error ? <p className="status-fail">{error}</p> : <p>Loading…</p>}
      </AdminShell>
    );
  }

  return (
    <AdminShell>
      <h1>Classifier</h1>
      <p style={MUTED}>
        Which classifier assigns the sensitivity tier to uploaded documents. Changes apply to new
        classifications; profiles cannot be edited, only replaced by a new version.
      </p>
      {error && <p className="status-fail">{error}</p>}
      {notice && <p className="status-ok">{notice}</p>}

      <section style={BOX}>
        <h2 style={{ marginTop: 0, fontSize: "1.1em" }}>In use</h2>
        {ov.active ? (
          <p style={{ margin: 0 }}>
            <strong>
              v{ov.active.version} {ov.active.name}
            </strong>{" "}
            — {describe(ov.active, ov)} · defenses {ov.active.defenses.join(", ")} · Presidio on
            <br />
            <span style={MUTED}>
              activated by {ov.active.activated_by ?? "?"}
              {ov.active.activated_at && `, ${new Date(ov.active.activated_at).toLocaleString()}`}
            </span>
          </p>
        ) : (
          <p style={{ margin: 0 }}>
            <strong>Environment settings</strong> (no profile activated yet):{" "}
            <code>{JSON.stringify(ov.env)}</code>
          </p>
        )}
        <p style={{ marginBottom: 0 }}>
          {ov.pending_classifications > 0
            ? `${ov.pending_classifications} classifications waiting or running. `
            : "No classifications waiting. "}
          <button type="button" onClick={onReclassifyAll}>
            Reclassify all files
          </button>
        </p>
        {!totpEnabled && (
          <p className="status-fail" style={{ marginBottom: 0 }}>
            Activating a profile needs two-factor authentication.{" "}
            <Link to="/settings/security">Enable it in Security settings.</Link>
          </p>
        )}
      </section>

      {review.length > 0 && (
        <section style={{ ...BOX, borderColor: "#d4a72c" }}>
          <h2 style={{ marginTop: 0, fontSize: "1.1em" }}>Lower tier proposed ({review.length})</h2>
          <p style={MUTED}>
            Reclassification gave these files a lower tier. They keep the higher tier until you
            accept the lower one.
          </p>
          <table style={{ width: "100%", borderCollapse: "collapse" }}>
            <tbody>
              {review.map((r) => (
                <tr key={r.classification_id} style={{ borderBottom: "1px solid #eaeef2" }}>
                  <td style={CELL}>{r.filename}</td>
                  <td style={CELL}>
                    kept <strong>{r.kept}</strong>, proposed <strong>{r.proposed}</strong>
                  </td>
                  <td style={{ ...CELL, ...MUTED }}>
                    {r.profile ? `v${r.profile.version} ${r.profile.name}` : "env"}
                  </td>
                  <td style={CELL}>
                    <button type="button" onClick={() => onDecide(r, "keep")}>
                      Keep {r.kept}
                    </button>{" "}
                    <button type="button" onClick={() => onDecide(r, "accept")}>
                      Accept {r.proposed}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      <NewProfileForm ov={ov} onCreated={refresh} />

      <h2 style={{ fontSize: "1.1em" }}>Profiles</h2>
      <p style={MUTED}>
        The canary check classifies {ov.canary_cases.length} built-in synthetic documents (clean,
        and with embedded instructions or hidden text) with the profile, so you see its behaviour
        before activating it. A run with errors (model unreachable) cannot be activated.
      </p>
      {ov.profiles.length === 0 ? (
        <p style={MUTED}>No profiles yet.</p>
      ) : (
        <table style={{ width: "100%", borderCollapse: "collapse" }}>
          <thead>
            <tr style={{ textAlign: "left", borderBottom: "2px solid #d0d7de" }}>
              <th style={CELL}>Ver.</th>
              <th style={CELL}>Name</th>
              <th style={CELL}>Classifier</th>
              <th style={CELL}>Defenses</th>
              <th style={CELL}>Canary</th>
              <th style={CELL}></th>
            </tr>
          </thead>
          <tbody>
            {ov.profiles.map((p) => (
              <ProfileRow key={p.id} p={p} ov={ov} totpEnabled={totpEnabled} onChanged={refresh} />
            ))}
          </tbody>
        </table>
      )}
    </AdminShell>
  );
}
