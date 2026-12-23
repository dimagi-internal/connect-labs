import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vitest/config';

export default defineConfig({
  resolve: {
    // The `@/` imports webpack and tsconfig resolve, so a test can load a real component.
    alias: { '@': fileURLToPath(new URL('.', import.meta.url)).slice(0, -1) },
  },
  test: {
    include: ['**/*.test.js'],
    exclude: ['node_modules/**'],
  },
});
