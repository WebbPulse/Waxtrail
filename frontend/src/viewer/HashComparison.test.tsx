/**
 * Tests that two hashes are shown in full and marked where they part.
 */

import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { firstDifference } from './hash-difference';
import { HashComparison } from './HashComparison';

afterEach(cleanup);

const EXPECTED = 'a'.repeat(64);

describe('firstDifference', () => {
  it('finds the first digit that differs', () => {
    expect(firstDifference('abcd', 'abxx')).toBe(2);
  });

  it('counts a missing digit as a difference', () => {
    expect(firstDifference('abcd', 'ab')).toBe(2);
  });

  it('finds nothing in equal hashes', () => {
    expect(firstDifference(EXPECTED, EXPECTED)).toBeNull();
  });
});

describe('HashComparison', () => {
  it.each([0, 31, 32, 63])('marks digit index %i in both hashes', (index) => {
    const found = `${'a'.repeat(index)}b${'c'.repeat(63 - index)}`;
    const { container } = render(<HashComparison expected={EXPECTED} found={found} />);
    const marks = Array.from(container.querySelectorAll('mark'), (mark) => mark.textContent);
    expect(marks).toEqual(['a', 'b']);
    const hashes = Array.from(container.querySelectorAll('code'), (code) => code.textContent);
    expect(hashes).toEqual([EXPECTED, found]);
    expect(screen.getByText(`They first differ at digit ${index + 1}.`)).toBeTruthy();
  });

  it('claims no difference when the hashes agree', () => {
    const { container } = render(<HashComparison expected={EXPECTED} found={EXPECTED} />);
    expect(container.querySelector('mark')).toBeNull();
    expect(screen.queryByText(/first differ/)).toBeNull();
  });
});
