"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";

import AppShell from "@/components/AppShell";
import { Alert, Button, Input, Label, Panel } from "@/components/ui";
import { api, type CompareSource } from "@/lib/api";

const EXAMPLES = ["black oversized t-shirt", "men's white sneakers", "grey hoodie", "slim fit denim jeans"];

const KIND_LABEL: Record<string, string> = {
  google_shopping: "covers the big marketplaces",
  shopify: "brand store",
  page: "search page, may block bots",
};

function CompareForm() {
  const router = useRouter();
  const [query, setQuery] = useState("");
  const [sources, setSources] = useState<CompareSource[] | null>(null);
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api
      .compareSources()
      .then((list) => {
        setSources(list);
        setChosen(new Set(list.filter((s) => s.available).map((s) => s.key)));
      })
      .catch((err) => setError(err instanceof Error ? err.message : "Could not load the shop list"));
  }, []);

  const toggle = (key: string) =>
    setChosen((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (chosen.size === 0) return setError("Pick at least one shop.");
    setBusy(true);
    setError(null);
    try {
      const job = await api.createComparison(query.trim(), [...chosen]);
      router.push(`/jobs/${job.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not start the comparison");
      setBusy(false);
    }
  };

  const googleOff = sources?.some((s) => s.key === "google_shopping" && !s.available);

  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight">Compare prices</h1>
        <p className="text-ink-muted text-sm mt-1">
          Search one product across marketplaces and brand stores, and see who sells it cheapest.
        </p>
      </div>
      <div className="grid grid-cols-[minmax(0,1fr)] lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)] gap-6 items-start">
        <Panel title="What are you looking for?">
          <form onSubmit={submit} className="flex flex-col gap-5">
            <div>
              <Label htmlFor="query">Product</Label>
              <Input
                id="query"
                required
                minLength={2}
                maxLength={200}
                placeholder="e.g. Bonkers Corner black oversized t-shirt"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
              <div className="flex flex-wrap items-center gap-2 text-sm mt-2">
                <span className="text-ink-muted">Try:</span>
                {EXAMPLES.map((ex) => (
                  <button
                    key={ex}
                    type="button"
                    onClick={() => setQuery(ex)}
                    className="border border-line px-2.5 py-1 font-mono text-xs hover:border-ink"
                  >
                    {ex}
                  </button>
                ))}
              </div>
            </div>

            <div>
              <Label>Shops to search</Label>
              {sources === null ? (
                <p className="text-sm text-ink-muted font-mono">Loading shops…</p>
              ) : (
                <ul className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  {sources.map((s) => (
                    <li key={s.key}>
                      <label
                        className={`flex items-start gap-3 border px-3 py-2 text-sm ${
                          s.available ? "border-line cursor-pointer hover:border-ink-muted" : "border-line opacity-50"
                        }`}
                        title={s.note ?? undefined}
                      >
                        <input
                          type="checkbox"
                          className="mt-0.5 h-4 w-4 accent-[var(--color-teal)]"
                          disabled={!s.available}
                          checked={chosen.has(s.key)}
                          onChange={() => toggle(s.key)}
                        />
                        <span className="min-w-0">
                          <span className="block font-semibold">{s.name.split(" (")[0]}</span>
                          <span className="block text-xs text-ink-muted">
                            {s.available ? KIND_LABEL[s.kind] ?? s.kind : "not configured"}
                          </span>
                        </span>
                      </label>
                    </li>
                  ))}
                </ul>
              )}
              {googleOff && (
                <p className="text-xs text-ink-muted mt-2">
                  Google Shopping is off because the server has no SerpApi key. Set SERPAPI_API_KEY to include Amazon,
                  Flipkart, Myntra, AJIO and Nykaa listings in one search.
                </p>
              )}
            </div>

            {error && <Alert>{error}</Alert>}
            <div>
              <Button type="submit" variant="primary" disabled={busy || query.trim().length < 2}>
                {busy ? "Starting…" : "Compare prices"}
              </Button>
            </div>
          </form>
        </Panel>

        <Panel title="How it works">
          <ol className="flex flex-col gap-3 text-sm">
            {[
              ["Google Shopping", "One search returns offers from Amazon, Flipkart, Myntra, AJIO, Nykaa and other Indian sellers."],
              ["Brand stores", "Shopify stores answer a product-search API directly: exact names, prices and links, no AI needed."],
              ["Marketplace pages", "We also read each marketplace's own search page with the AI. Many block bots; when they do, it's reported, not guessed."],
              ["Match and rank", "Offers whose titles don't match your words are set aside. The rest are sorted by price, cheapest first."],
            ].map(([title, text], i) => (
              <li key={title} className="flex gap-3">
                <span className="font-mono text-gold w-5 shrink-0">{i + 1}</span>
                <span>
                  <span className="font-semibold">{title}.</span> <span className="text-ink-muted">{text}</span>
                </span>
              </li>
            ))}
          </ol>
        </Panel>
      </div>
    </div>
  );
}

export default function ComparePage() {
  return (
    <AppShell>
      <CompareForm />
    </AppShell>
  );
}
