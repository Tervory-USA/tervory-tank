/** Studio media the forge renders for each checked product (same names as the Rig room). */
export const PACKSHOTS = ["front", "three-quarter", "side", "top"] as const;
export const STUDIO_FILES: string[] = [...PACKSHOTS.flatMap(name => [`${name}.png`, `${name}.jpg`]), "turntable.mp4"];
export const STUDIO_LABELS: Record<string, string> = {
  front: "Front", "three-quarter": "Three-quarter", side: "Side", top: "Top",
};
