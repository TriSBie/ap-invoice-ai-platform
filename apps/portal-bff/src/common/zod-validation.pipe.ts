import type { PipeTransform } from "@nestjs/common";
import type { z } from "zod";
import { ApiException } from "./api-error.js";

/** Validates a request body against a zod schema and returns the typed, parsed value. */
export class ZodValidationPipe<T> implements PipeTransform<unknown, T> {
  constructor(private readonly schema: z.ZodType<T>) {}

  transform(value: unknown): T {
    const result = this.schema.safeParse(value);
    if (!result.success) {
      throw new ApiException(400, "VALIDATION_ERROR", "Request body is invalid");
    }
    return result.data;
  }
}
