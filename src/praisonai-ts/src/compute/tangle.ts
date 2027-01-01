/**
 * Run commands in a Tangle sandbox, through Tangle's package:
 * `npm install @tangle-network/sandbox`.
 *
 * ```ts
 * const agent = new Agent({ instructions: '...', sandbox: 'tangle' });   // TANGLE_API_KEY
 * ```
 *
 * Python parity: `praisonai_sandbox.compute.tangle.TangleCompute`.
 *
 * Uses documented SDK methods: `Sandbox` client, `create`, `exec`, `delete`.
 * https://docs.tangle.tools/sandbox/quickstart
 *
 * TODO: Durable sessions (`dispatchPrompt`, `session`) are not mapped onto
 * ComputeProvider. This adapter runs commands.
 */
import { setHidden } from '../utils/hidden';
import { optionalImport } from '../utils/optional-import';
import { RemoteCommand, RemoteCompute, RemoteExit } from './remote';
import { ComputeConfig, ComputeError } from './types';

export interface TangleComputeOptions {
  /** Default: TANGLE_API_KEY. */
  apiKey?: string;
  /** Default: TANGLE_BASE_URL, then SANDBOX_BASE_URL, else `https://sandbox.tangle.tools`. */
  baseUrl?: string;
}

interface TangleExecResult { stdout: string; stderr: string; exitCode: number }
interface TangleSandbox {
  id: string;
  exec(command: string, options?: Record<string, unknown>): Promise<TangleExecResult>;
  delete(): Promise<unknown>;
}

const DEFAULT_BASE_URL = 'https://sandbox.tangle.tools';
const PRAISONAI_DEFAULT_IMAGES = new Set(['python:3.12-slim', 'python:3.11-slim']);

export class TangleCompute extends RemoteCompute<TangleSandbox> {
  readonly name = 'tangle';
  private readonly apiKey!: string;
  private readonly baseUrl: string;

  constructor(options: TangleComputeOptions = {}) {
    super();
    setHidden(this, { apiKey: options.apiKey ?? process.env.TANGLE_API_KEY ?? '' });
    this.baseUrl = (
      options.baseUrl
      ?? process.env.TANGLE_BASE_URL
      ?? process.env.SANDBOX_BASE_URL
      ?? DEFAULT_BASE_URL
    ).replace(/\/+$/, '');
  }

  async isAvailable(): Promise<boolean> {
    return this.apiKey !== '';
  }

  protected async create(config: ComputeConfig, lifetimeSeconds: number): Promise<{ id: string; handle: TangleSandbox }> {
    if (!this.apiKey) throw new ComputeError('Tangle needs an API key: set TANGLE_API_KEY or pass apiKey.', this.name);
    // @ts-ignore: an optional package, so its types may not be there.
    const { Sandbox } = (await optionalImport('@tangle-network/sandbox', () => import('@tangle-network/sandbox'), { neededBy: 'TangleCompute' })) as any;
    const client = new Sandbox({ apiKey: this.apiKey, baseUrl: this.baseUrl });
    const image = config.image && !PRAISONAI_DEFAULT_IMAGES.has(config.image) ? config.image : undefined;
    const resources = (config.cpu || config.memoryMb)
      ? { ...(config.cpu ? { cpuCores: config.cpu } : {}), ...(config.memoryMb ? { memoryMB: config.memoryMb } : {}) }
      : undefined;
    const createOptions = {
      agent: false,
      idleTimeoutSeconds: lifetimeSeconds,
      deleteAfterStoppedSeconds: lifetimeSeconds,
      ...(image ? { environment: image } : {}),
      ...(config.env ? { env: config.env } : {}),
      ...(resources ? { resources } : {}),
      ...(config.networking?.type === 'none' ? { egressPolicy: { mode: 'blocked' } } : {}),
      ...config.options,
    };
    const sandbox: TangleSandbox = await client.create(createOptions);
    return { id: sandbox.id, handle: sandbox };
  }

  protected async run(sandbox: TangleSandbox, command: string, options: RemoteCommand): Promise<RemoteExit> {
    try {
      const { stdout, stderr, exitCode } = await sandbox.exec(command, {
        cwd: options.cwd,
        env: options.env,
        timeoutMs: options.timeoutSeconds * 1000,
      });
      return { stdout, stderr, exitCode };
    } catch (error) {
      const failed = error as Partial<TangleExecResult> & Error & { code?: string };
      if (failed.code === 'TIMEOUT' || failed.name === 'TimeoutError') {
        return { stdout: failed.stdout ?? '', stderr: failed.stderr ?? '', exitCode: null, timedOut: true };
      }
      throw error;
    }
  }

  protected async destroy(sandbox: TangleSandbox): Promise<void> {
    await sandbox.delete();
  }
}
