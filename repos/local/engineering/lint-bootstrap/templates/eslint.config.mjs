import js from "@eslint/js";
import tseslint from "typescript-eslint";
import sonarjs from "eslint-plugin-sonarjs";

export default tseslint.config(
  js.configs.recommended,
  ...tseslint.configs.recommended,
  sonarjs.configs.recommended,
  {
    rules: {
      complexity: ["warn", 10],
      "max-depth": ["warn", 4],
      "max-statements": ["warn", 50],
      "max-params": ["warn", 5],
      "max-lines": ["warn", { max: 500, skipBlankLines: true }],
      "max-lines-per-function": ["warn", { max: 100, skipBlankLines: true }],
      "sonarjs/cognitive-complexity": ["error", 15],
      // 与 ESLint 核心 max-lines-per-function 重复，关闭
      "sonarjs/max-lines-per-function": "off",
    },
  },
  {
    ignores: ["dist/**", "build/**", "coverage/**", "node_modules/**", "**/*.d.ts"],
  },
);
