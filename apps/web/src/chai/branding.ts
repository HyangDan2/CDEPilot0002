export const BRAND = {
  brand: "HD2Lab",
  tagline: "Beyond Dimensions",
  persona: "ChunHyang",
  // MW-P01: product rename (CDEPilot0002 Micro Agent). Desktop and server builds share one name.
  chai: { name: "Micro Agent", full: "Micro Agent" },
  ch2ai: { name: "Micro Agent", full: "Micro Agent Server" },
} as const;

export const productOf = (desktop: boolean) => (desktop ? BRAND.chai : BRAND.ch2ai);
