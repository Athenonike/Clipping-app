import { Ajv2020, type ValidateFunction } from "ajv/dist/2020.js";
import addFormatsModule from "ajv-formats";
import { contractsSchema, jobRegistry, type JobPayloads, type JobType } from "./generated/registry.js";

export * from "./generated/types.js";
export * from "./generated/registry.js";

// ajv-formats ships CJS; normalize the default export under NodeNext.
const addFormats = (addFormatsModule as unknown as { default?: typeof addFormatsModule }).default ?? addFormatsModule;

const ajv = new Ajv2020({ allErrors: true, strict: false, useDefaults: true });
(addFormats as unknown as (a: Ajv2020) => void)(ajv);
ajv.addSchema(contractsSchema as unknown as object);

const cache = new Map<string, ValidateFunction>();

export type DefName = keyof (typeof contractsSchema)["$defs"];

export class ContractError extends Error {
  constructor(
    public readonly def: string,
    public readonly errors: unknown,
  ) {
    super(`Value does not match contract ${def}: ${ajv.errorsText(errors as never)}`);
  }
}

/** Validate `value` against a $def in contracts.schema.json. Fills schema defaults in place. */
export function validate<T>(def: DefName, value: unknown): T {
  let fn = cache.get(def);
  if (!fn) {
    fn = ajv.getSchema(`${contractsSchema.$id}#/$defs/${def}`);
    if (!fn) throw new Error(`Unknown contract ${def}`);
    cache.set(def, fn);
  }
  if (!fn(value)) throw new ContractError(def, fn.errors);
  return value as T;
}

export function isJobType(type: string): type is JobType {
  return Object.prototype.hasOwnProperty.call(jobRegistry, type);
}

/** Validate a job payload against the schema registered for its type. */
export function validateJobPayload<K extends JobType>(type: K, payload: unknown): JobPayloads[K] {
  if (!isJobType(type)) throw new Error(`Unknown job type ${type}`);
  return validate<JobPayloads[K]>(jobRegistry[type].payload as DefName, payload);
}
