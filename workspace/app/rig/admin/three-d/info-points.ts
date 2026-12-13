export type Position = [number, number, number];
export type InfoPoint = { id?: string; position_mm: Position; title: string; text: string };

export const MAX_POINTS = 32;
export const MAX_TITLE = 80;
export const MAX_TEXT = 500;

export function validPoints(value: unknown): value is InfoPoint[] {
  return Array.isArray(value) && value.length <= MAX_POINTS &&
    new Set(value.filter(point => point?.id).map(point => point.id)).size === value.filter(point => point?.id).length && value.every(point =>
    point && (point.id === undefined || /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(point.id)) && Array.isArray(point.position_mm) && point.position_mm.length === 3 &&
    point.position_mm.every((axis: unknown) => typeof axis === "number" && Number.isFinite(axis) && Math.abs(axis) <= 100_000) &&
    typeof point.title === "string" && point.title.trim() && [...point.title].length <= MAX_TITLE &&
    typeof point.text === "string" && point.text.trim() && [...point.text].length <= MAX_TEXT);
}
