export const BRAND = {
  brand: "HD2Lab",
  tagline: "Beyond Dimensions",
  persona: "ChunHyang",
  chai: { name: "CHAI", full: "Curated Harness AI" },
  ch2ai: { name: "CH2AI", full: "Curated Harness AI Server" },
} as const;

export const productOf = (desktop: boolean) => (desktop ? BRAND.chai : BRAND.ch2ai);
