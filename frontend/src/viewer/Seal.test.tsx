import { cleanup, render } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { Seal } from './Seal';
import { rimNotches, sealOutline } from './seal-geometry';

const HASH = 'fa9c5a4f9d063914d94194b3b4bcbfa6950ceae52bb7f5b0d6b2b37c8dcc239d';

afterEach(cleanup);

describe('the shape of a seal', () => {
  it('is the same every time for one hash', () => {
    expect(sealOutline(HASH)).toBe(sealOutline(HASH));
    expect(rimNotches(HASH)).toBe(rimNotches(HASH));
  });

  it('changes with a single digit of the hash', () => {
    const altered = `0${HASH.slice(1)}`;
    expect(sealOutline(altered)).not.toBe(sealOutline(HASH));
    expect(rimNotches(altered)).not.toBe(rimNotches(HASH));
  });

  it('has one notch for each of the first 32 digits', () => {
    expect(rimNotches(HASH).match(/M/g)).toHaveLength(32);
  });
});

describe('drawing a seal', () => {
  it('hides the picture from assistive tools, which read the words beside it', () => {
    const { container } = render(<Seal hash={HASH} size={40} />);
    expect(container.querySelector('svg')?.getAttribute('aria-hidden')).toBe('true');
  });

  it('draws nothing for text that is not a hash', () => {
    const { container } = render(<Seal hash="a" size={40} />);
    expect(container.innerHTML).toBe('');
  });
});
