/**
 * Standardized Chart.js wrappers with corporate palette, theme awareness, and lifecycle cleanup.
 */

const activeCharts = new Map();

export const PALETTE = {
  navy: "#0F4C81",
  blue: "#0284C7",
  sky: "#38BDF8",
  emerald: "#059669",
  amber: "#D97706",
  red: "#DC2626",
  slate: "#64748B",
  indigo: "#4F46E5",
};

function getThemeColors() {
  const cs = getComputedStyle(document.documentElement);
  return {
    grid: cs.getPropertyValue("--chart-grid").trim() || "rgba(15,23,42,0.08)",
    tick: cs.getPropertyValue("--chart-tick").trim() || "#64748B",
    text: cs.getPropertyValue("--text-primary").trim() || "#0F172A",
  };
}

export function destroyAllCharts() {
  for (const chart of activeCharts.values()) {
    try {
      chart.destroy();
    } catch {
      // ignore
    }
  }
  activeCharts.clear();
}

export function destroyChart(canvasId) {
  const existing = activeCharts.get(canvasId);
  if (existing) {
    try {
      existing.destroy();
    } catch {
      // ignore
    }
    activeCharts.delete(canvasId);
  }
}

export function createChart(canvasId, config) {
  if (typeof window.Chart === "undefined") {
    return null;
  }
  destroyChart(canvasId);
  const el = document.getElementById(canvasId);
  if (!el) return null;

  const theme = getThemeColors();
  const baseOptions = {
    responsive: true,
    maintainAspectRatio: false,
    interaction: { mode: "index", intersect: false },
    plugins: {
      legend: {
        position: "bottom",
        labels: {
          color: theme.tick,
          boxWidth: 12,
          usePointStyle: true,
          font: { size: 11 },
        },
      },
    },
  };

  const merged = {
    ...config,
    options: {
      ...baseOptions,
      ...(config.options || {}),
      plugins: {
        ...baseOptions.plugins,
        ...((config.options && config.options.plugins) || {}),
      },
    },
  };

  if (merged.options.scales) {
    for (const axis of Object.values(merged.options.scales)) {
      if (!axis) continue;
      axis.ticks = { color: theme.tick, font: { size: 11 }, ...(axis.ticks || {}) };
      axis.grid = { color: theme.grid, ...(axis.grid || {}) };
    }
  }

  const instance = new window.Chart(el, merged);
  activeCharts.set(canvasId, instance);
  return instance;
}
