// @vitest-environment node

import { globSync, readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

/** A colour, font or corner radius written out instead of read from the theme. */
const HARD_CODED =
  /#[0-9a-f]{3,8}\b(?=[;'" ])|\b(?:rgb|hsl|oklch|oklab|lab|lch|color-mix)a?\(|(?:font-family|font-weight|border-radius|fontFamily|fontWeight|borderRadius):(?! *(?:var\(|inherit))/i;

describe('the theme', () => {
  it('is the only file that sets colours, fonts and radii', () => {
    const files = globSync('src/**/*.{css,ts,tsx}').filter(
      (file) => file !== 'src/theme.css' && !file.includes('.test.'),
    );
    expect(files).toContain('src/styles.css');
    const offenders = files.flatMap((file) =>
      readFileSync(file, 'utf8')
        .split('\n')
        .map((line, index) => `${file}:${String(index + 1)} ${line.trim()}`)
        .filter((line) => HARD_CODED.test(line)),
    );
    expect(offenders).toEqual([]);
  });
});
