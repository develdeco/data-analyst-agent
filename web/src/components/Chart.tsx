import { useEffect, useRef, useState } from "react";
import type { Loader } from "vega";
import type { VisualizationSpec } from "vega-embed";
import type { ChartArtifact } from "../api/types";
import { useColorScheme } from "./basics";

const CHART_HEIGHT = 280;
const NO_CONTAINER_WIDTH = ["hconcat", "vconcat", "concat", "facet", "repeat"];

function cssVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

/** Vega-Lite config that makes a chart look like the page (reads the CSS variables). */
function themeConfig(): Record<string, unknown> {
  const muted = cssVar("--muted");
  const line = cssVar("--line");
  const strong = cssVar("--line-strong");
  const font = cssVar("--font");
  return {
    background: null,
    font,
    view: { stroke: "transparent" },
    axis: {
      labelColor: muted,
      titleColor: muted,
      gridColor: line,
      domainColor: strong,
      tickColor: strong,
      labelFontSize: 11,
      titleFontSize: 11,
      titleFontWeight: 500,
      labelPadding: 4,
    },
    legend: {
      labelColor: muted,
      titleColor: muted,
      labelFontSize: 11,
      titleFontSize: 11,
      symbolType: "circle",
    },
    range: {
      category: [1, 2, 3, 4, 5, 6, 7, 8].map((i) => cssVar(`--series-${i}`)),
      ramp: [cssVar("--series-ramp-lo"), cssVar("--series-ramp-hi")],
    },
    mark: { color: cssVar("--series-1") },
    line: { strokeWidth: 2, point: false },
    point: { filled: true, size: 48 },
    bar: { cornerRadiusEnd: 2 },
    arc: { stroke: cssVar("--surface") },
  };
}

/** The agent's spec sized to its container. The title is shown by the card, not the chart. */
export function responsiveSpec(spec: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = { ...spec };
  delete out.title;
  const sizable = !NO_CONTAINER_WIDTH.some((k) => k in out);
  if (sizable && out.width === undefined) out.width = "container";
  if (out.height === undefined && sizable) out.height = CHART_HEIGHT;
  if (out.autosize === undefined) out.autosize = { type: "fit", contains: "padding" };
  return out;
}

/** A loader that refuses every URL: a chart draws the rows it was given, nothing else (a spec
 * written by the model must not be able to make the browser fetch data or images). */
export function offlineLoader(load: () => Loader): Loader {
  const l = load();
  l.sanitize = () => Promise.reject(new Error("remote loading is disabled in charts"));
  return l;
}

export function Chart({ chart }: { chart: ChartArtifact }) {
  const host = useRef<HTMLDivElement>(null);
  const [error, setError] = useState<string | null>(null);
  const scheme = useColorScheme();

  useEffect(() => {
    const el = host.current;
    if (!el || !chart.valid) return;
    let cancelled = false;
    let finalize: (() => void) | undefined;
    let observer: ResizeObserver | undefined;
    setError(null);
    void Promise.all([import("vega-embed"), import("vega")])
      .then(([{ default: embed }, { loader }]) =>
        embed(el, responsiveSpec(chart.spec) as VisualizationSpec, {
          actions: false,
          renderer: "svg",
          mode: "vega-lite",
          config: themeConfig(),
          tooltip: { theme: scheme },
          loader: offlineLoader(loader),
        }),
      )
      .then((result) => {
        if (cancelled) {
          result.finalize();
          return;
        }
        finalize = () => result.finalize();
        let last = el.clientWidth;
        observer = new ResizeObserver(() => {
          // a chart drawn in a hidden or narrow container must follow its container
          if (Math.abs(el.clientWidth - last) < 2) return;
          last = el.clientWidth;
          void result.view.resize().runAsync();
        });
        observer.observe(el);
      })
      .catch((e: unknown) => {
        if (!cancelled) setError(e instanceof Error ? e.message : String(e));
      });
    return () => {
      cancelled = true;
      observer?.disconnect();
      finalize?.();
    };
  }, [chart, scheme]);

  return (
    <figure className="chart">
      <figcaption>{chart.title || chart.chart_id}</figcaption>
      {chart.valid ? (
        <div className="chart-body" ref={host} role="img" aria-label={chart.title || "Chart"} />
      ) : (
        <div className="banner tone-warn">
          This chart could not be drawn: {chart.errors.join("; ") || "invalid spec"}.
        </div>
      )}
      {error && <div className="banner tone-warn">The chart failed to render: {error}</div>}
    </figure>
  );
}
