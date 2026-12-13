import { defineConfig } from "eslint/config";
import tseslint from "typescript-eslint";
import reactHooks from "eslint-plugin-react-hooks";

const httpMessage = "Use request or requestWithStatus in src/api/http.ts.";

export default defineConfig([
  {
    files: ["**/*.{ts,tsx}"],
    languageOptions: { parser: tseslint.parser },
    plugins: {
      "@typescript-eslint": tseslint.plugin,
      "react-hooks": reactHooks,
    },
    rules: {
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/exhaustive-deps": "warn",
      "@typescript-eslint/no-duplicate-enum-values": "error",
      "@typescript-eslint/no-non-null-asserted-optional-chain": "error",
      "no-duplicate-case": "error",
      "no-dupe-keys": "error",
      "no-fallthrough": "error",
      "no-unreachable": "error",
      "no-unsafe-finally": "error",
      "no-async-promise-executor": "error",
      "no-constant-binary-expression": "error",
    },
  },
  {
    files: ["src/**/*.{ts,tsx}"],
    ignores: ["src/api/http.ts"],
    rules: {
      "no-restricted-globals": [
        "error",
        { name: "fetch", message: httpMessage },
        { name: "XMLHttpRequest", message: httpMessage },
      ],
      "no-restricted-properties": [
        "error",
        { object: "window", property: "fetch", message: httpMessage },
        { object: "globalThis", property: "fetch", message: httpMessage },
        { object: "window", property: "XMLHttpRequest", message: httpMessage },
        {
          object: "globalThis",
          property: "XMLHttpRequest",
          message: httpMessage,
        },
      ],
    },
  },
  {
    files: ["src/api/**/*.{ts,tsx}"],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          patterns: [
            {
              group: [
                "**/pages",
                "**/pages/**",
                "**/components",
                "**/components/**",
              ],
              message: "Keep API types and transport independent of views.",
            },
          ],
        },
      ],
    },
  },
]);
