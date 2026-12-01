// How a sentence feels, so it can be said that way and the orb can show it.
//
// There is no emotion control in the voice model (it takes a voice and a speed), so the tone comes from what
// can be controlled honestly: the pace, and the colour of the orb. Plain rules on the wording: nothing here
// is sent anywhere, and nothing it decides can change what is said or run.

export type Mood = 'calm' | 'upbeat' | 'careful' | 'sorry' | 'curious';

const RULES: [Mood, RegExp][] = [
  ['sorry', /\b(sorry|apolog\w*|unfortunately|couldn'?t|could not|failed|didn'?t work|doesn'?t work|can'?t|cannot)\b/i],
  ['careful', /\b(careful|warning|be sure|make sure|danger\w*|risky|destructive|only against|in scope|authori[sz]ed|do not|don'?t)\b/i],
  ['upbeat', /!|\b(great|nice|good news|found it|success\w*|solved|got it|there it is|well done|perfect|excellent|nice work)\b/i],
  ['curious', /\?\s*$/],
];

export function moodOf(sentence: string): Mood {
  for (const [mood, rule] of RULES) if (rule.test(sentence)) return mood;
  return 'calm';
}

/** Speaking pace for each mood: brighter is a little quicker, careful and sorry a little slower. */
export const SPEED: Record<Mood, number> = { calm: 1.0, upbeat: 1.06, careful: 0.94, sorry: 0.92, curious: 1.0 };

/** The orb's two colours for each mood. */
export const TINT: Record<Mood, [string, string]> = {
  calm: ['#6ee7b7', '#7dd3fc'],
  upbeat: ['#fcd34d', '#6ee7b7'],
  careful: ['#fbbf24', '#fb923c'],
  sorry: ['#c4b5fd', '#93c5fd'],
  curious: ['#7dd3fc', '#a5b4fc'],
};

/** A short sound to make while the answer is being worked out, so there is never dead air. */
export const ACKNOWLEDGEMENTS = ['Let me see.', 'One moment.', 'Okay, let me look.', 'Hmm, let me think.'];
