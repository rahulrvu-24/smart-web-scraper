"use client";

import { useState } from "react";

import { Panel } from "@/components/ui";
import type { ComparisonData, Item, Offer, SourceSummary } from "@/lib/api";

const rupees = (n: number) => `₹${n.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
const price = (n: number | null) => (n == null ? "—" : n.toLocaleString("en-IN", { maximumFractionDigits: 2 }));

export function isItemList(value: unknown): value is Item[] {
  return Array.isArray(value) && value.length > 0 && value.every((v) => v && typeof v === "object" && "name" in v);
}

function ItemLink({ item }: { item: Item }) {
  return item.url ? (
    <a href={item.url} target="_blank" rel="noreferrer" className="underline decoration-line underline-offset-2 hover:decoration-ink">
      {item.name}
    </a>
  ) : (
    <span>{item.name}</span>
  );
}

/** Items (name, price, link) grouped under their page section. */
export function ItemsTable({ items, showSection = true }: { items: Item[]; showSection?: boolean }) {
  const groups = new Map<string, Item[]>();
  for (const item of items) {
    const key = (showSection && item.section) || "";
    groups.set(key, [...(groups.get(key) ?? []), item]);
  }
  return (
    <div className="flex flex-col gap-4">
      {[...groups.entries()].map(([section, rows]) => (
        <div key={section || "_"}>
          {section && <h3 className="text-xs uppercase tracking-wide text-ink-muted mb-1">{section}</h3>}
          <table className="w-full text-sm">
            <tbody>
              {rows.map((item, i) => (
                <tr key={`${item.name}-${i}`} className="border-b border-line last:border-b-0 align-top">
                  <td className="py-2 pr-3">
                    <ItemLink item={item} />
                    {item.details && <div className="text-xs text-ink-muted mt-0.5">{item.details}</div>}
                  </td>
                  <td className="py-2 pr-3 text-right font-mono whitespace-nowrap">{price(item.price)}</td>
                  <td className="py-2 w-16 text-right whitespace-nowrap">
                    {item.url ? (
                      <a href={item.url} target="_blank" rel="noreferrer" className="font-mono text-xs text-teal hover:underline">
                        link ↗
                      </a>
                    ) : (
                      <span className="font-mono text-xs text-raw-text">no link</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
    </div>
  );
}

/** Result of "extract everything": what the page is, then every item with its link. */
export function AutoResult({ data }: { data: Record<string, unknown> }) {
  const items = (Array.isArray(data.items) ? data.items : []) as Item[];
  const linked = items.filter((i) => i.url).length;
  return (
    <Panel
      title="Everything on the page"
      action={
        <span className="font-mono text-xs text-ink-muted">
          {items.length} items · {linked} with links
        </span>
      }
    >
      <div className="flex flex-col gap-5">
        <div>
          <div className="font-semibold">{String(data.page_title ?? "Untitled page")}</div>
          {data.page_type != null && <div className="font-mono text-xs text-gold mt-0.5">{String(data.page_type)}</div>}
          {data.summary != null && <p className="text-sm text-ink-muted mt-2">{String(data.summary)}</p>}
        </div>
        {items.length ? <ItemsTable items={items} /> : <p className="text-sm text-raw-text">No items found.</p>}
      </div>
    </Panel>
  );
}

const STATUS_STYLE: Record<SourceSummary["status"], string> = {
  ok: "border-teal text-teal",
  empty: "border-line text-ink-muted",
  blocked: "border-raw-tag text-raw-tag",
  failed: "border-raw-tag text-raw-tag",
  skipped: "border-line text-raw-text",
};
const STATUS_LABEL: Record<SourceSummary["status"], string> = {
  ok: "offers",
  empty: "no matches",
  blocked: "blocked",
  failed: "failed",
  skipped: "skipped",
};

function OfferRow({ offer, best }: { offer: Offer; best: boolean }) {
  return (
    <tr className={`border-b border-line last:border-b-0 align-top ${best ? "bg-paper" : ""}`}>
      <td className="py-2.5 pr-3 w-32">
        <div className="font-semibold text-sm">{offer.store}</div>
        {best && <div className="font-mono text-[0.7rem] text-teal mt-0.5">BEST PRICE</div>}
      </td>
      <td className="py-2.5 pr-3 text-sm">
        {offer.url ? (
          <a href={offer.url} target="_blank" rel="noreferrer" className="underline decoration-line underline-offset-2 hover:decoration-ink">
            {offer.title}
          </a>
        ) : (
          offer.title
        )}
        <div className="font-mono text-[0.7rem] text-ink-muted mt-0.5">match {Math.round(offer.match * 100)}%</div>
      </td>
      <td className={`py-2.5 text-right font-mono whitespace-nowrap ${best ? "text-teal font-semibold" : ""}`}>{rupees(offer.price)}</td>
    </tr>
  );
}

/** Result of a price comparison: the best offer, every matching offer by price, and how each shop did. */
export function ComparisonResult({ data }: { data: ComparisonData }) {
  const [showOthers, setShowOthers] = useState(false);
  const best = data.best_offer;
  const highest = data.offers.length ? data.offers[data.offers.length - 1].price : null;
  return (
    <div className="flex flex-col gap-6">
      <div className="border border-teal bg-white p-5 flex flex-wrap items-center justify-between gap-4">
        {best ? (
          <>
            <div className="min-w-0">
              <div className="text-xs uppercase tracking-wide text-ink-muted">Best price for “{data.query}”</div>
              <div className="font-mono text-3xl text-teal mt-1">{rupees(best.price)}</div>
              <div className="text-sm mt-1">
                at <span className="font-semibold">{best.store}</span> · {best.title}
              </div>
              {highest != null && highest > best.price && (
                <div className="text-xs text-ink-muted mt-1">
                  Saves {rupees(highest - best.price)} over the most expensive matching offer · {data.stores_compared} stores
                  compared
                </div>
              )}
            </div>
            {best.url && (
              <a href={best.url} target="_blank" rel="noreferrer" className="bg-ink text-white px-4 py-2 text-sm font-semibold hover:bg-teal">
                Open offer ↗
              </a>
            )}
          </>
        ) : (
          <div className="text-sm text-ink-muted">
            No offers matched “{data.query}”. Try fewer or more general words, or pick more shops.
          </div>
        )}
      </div>

      <div className="flex flex-wrap gap-2">
        {data.sources.map((s) => (
          <span
            key={s.key}
            title={s.message ?? undefined}
            className={`border px-2.5 py-1 font-mono text-xs ${STATUS_STYLE[s.status]}`}
          >
            {s.name.split(" (")[0]} · {s.status === "ok" ? `${s.offers} ${STATUS_LABEL.ok}` : STATUS_LABEL[s.status]}
          </span>
        ))}
      </div>

      {data.offers.length > 0 && (
        <Panel title="Matching offers, cheapest first" action={<span className="font-mono text-xs text-ink-muted">{data.offers.length} offers</span>}>
          <table className="w-full">
            <tbody>
              {data.offers.map((o, i) => (
                <OfferRow key={`${o.store}-${o.title}-${o.price}-${i}`} offer={o} best={i === 0} />
              ))}
            </tbody>
          </table>
        </Panel>
      )}

      {data.other_offers.length > 0 && (
        <div>
          <button className="text-sm text-ink-muted hover:text-ink" onClick={() => setShowOthers((v) => !v)}>
            {showOthers ? "Hide" : "Show"} {data.other_offers.length} results that didn&apos;t closely match
          </button>
          {showOthers && (
            <div className="mt-3">
              <Panel>
                <table className="w-full">
                  <tbody>
                    {data.other_offers.map((o, i) => (
                      <OfferRow key={`${o.store}-${o.title}-${i}`} offer={o} best={false} />
                    ))}
                  </tbody>
                </table>
              </Panel>
            </div>
          )}
        </div>
      )}

      <Panel title="How each shop was searched">
        <table className="w-full text-sm">
          <tbody>
            {data.sources.map((s) => (
              <tr key={s.key} className="border-b border-line last:border-b-0 align-top">
                <td className="py-2 pr-3 w-48">{s.name}</td>
                <td className={`py-2 pr-3 font-mono text-xs w-24 ${STATUS_STYLE[s.status].split(" ")[1]}`}>{s.status}</td>
                <td className="py-2 pr-3 font-mono text-xs text-ink-muted w-28">{s.method ?? "—"}</td>
                <td className="py-2 text-xs text-ink-muted">{s.message ?? `${s.offers} offers found`}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>
    </div>
  );
}
