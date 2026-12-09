export declare const RIG_MODEL_PATH: RegExp;
export declare const RIG_MODEL_PREFIX: string;
export declare function serveRigModel(
  request: Request,
  env: { RIG_MODELS?: { get(key: string): Promise<{ body: ReadableStream<Uint8Array>; size: number } | null> } },
  ctx: { waitUntil(promise: Promise<unknown>): void },
  cache?: { match(request: Request): Promise<Response | undefined>; put(request: Request, response: Response): Promise<void> },
): Promise<Response | null>;
