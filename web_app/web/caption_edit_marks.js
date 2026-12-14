// Compare accepted edits within each sentence, preserving the exact caption text.
const captionTokens = /\s+|[\p{L}\p{M}\p{N}]+|[^\s]/gu;
const captionDisplay = new WeakMap();
const captionEditCache = new WeakMap();

function captionEditDiff(raw, revised) {
  const before = [...raw.matchAll(captionTokens)];
  const after = [...revised.matchAll(captionTokens)];
  let start = 0;
  while (start < before.length && start < after.length && before[start][0] === after[start][0]) start++;
  let endBefore = before.length;
  let endAfter = after.length;
  while (endBefore > start && endAfter > start && before[endBefore - 1][0] === after[endAfter - 1][0]) {
    endBefore--;
    endAfter--;
  }

  const a = before.slice(start, endBefore);
  const b = after.slice(start, endAfter);
  const matched = [new Set(), new Set()];
  // Very long sentences still show the changed middle without a quadratic search.
  if (a.length && b.length && a.length * b.length <= 100000) {
    const width = b.length + 1;
    const lengths = new Uint16Array((a.length + 1) * width);
    for (let i = a.length - 1; i >= 0; i--) {
      for (let j = b.length - 1; j >= 0; j--) {
        const next = (i + 1) * width + j;
        lengths[i * width + j] = a[i][0] === b[j][0]
          ? lengths[next + 1] + 1
          : Math.max(lengths[next], lengths[i * width + j + 1]);
      }
    }
    let i = 0;
    let j = 0;
    while (i < a.length && j < b.length) {
      if (a[i][0] === b[j][0]) {
        matched[0].add(i++);
        matched[1].add(j++);
      } else if (lengths[(i + 1) * width + j] >= lengths[i * width + j + 1]) {
        i++;
      } else {
        j++;
      }
    }
  }

  return [a, b].map((tokens, side) => {
    const ranges = [];
    for (const [index, token] of tokens.entries()) {
      if (matched[side].has(index)) continue;
      const end = token.index + token[0].length;
      const last = ranges.at(-1);
      if (last?.[1] === token.index) last[1] = end;
      else ranges.push([token.index, end]);
    }
    return ranges;
  });
}

function captionChangeRanges(box, segments, raw, revised) {
  const ranges = [[], []];
  const nextCache = new Map();
  const previousCache = captionEditCache.get(box);
  captionEditCache.set(box, nextCache);
  if (!Array.isArray(segments) ||
      segments.some(segment => typeof segment?.raw !== 'string' || typeof segment.text !== 'string') ||
      segments.map(segment => segment.raw).join('') !== raw ||
      segments.map(segment => segment.text).join('') !== revised) return ranges;

  const offsets = [0, 0];
  for (const segment of segments) {
    if (segment.status === 'corrected' && segment.raw !== segment.text) {
      let diff = previousCache?.get(segment.id);
      if (!diff || diff.raw !== segment.raw || diff.revised !== segment.text) {
        diff = {raw: segment.raw, revised: segment.text, ranges: captionEditDiff(segment.raw, segment.text)};
      }
      nextCache.set(segment.id, diff);
      for (const [side, changes] of diff.ranges.entries()) {
        for (const [start, end] of changes) ranges[side].push([start + offsets[side], end + offsets[side]]);
      }
    }
    offsets[0] += segment.raw.length;
    offsets[1] += segment.text.length;
  }
  return ranges;
}

function paintPosteditCaption(paragraph, pane, text, ranges, markClass) {
  const placeholder = !text;
  const display = text || '원음을 기다리고 있습니다.';
  const key = ranges.join(';');
  if (paragraph.textContent === display &&
      paragraph.classList.contains('placeholder') === placeholder &&
      (captionDisplay.get(paragraph) || '') === key) return;
  const follow = pane.scrollHeight - pane.scrollTop - pane.clientHeight < 100;
  paragraph.className = placeholder ? 'placeholder' : '';
  if (ranges.length) {
    const fragment = document.createDocumentFragment();
    let cursor = 0;
    for (const [start, end] of ranges) {
      fragment.append(display.slice(cursor, start));
      const mark = document.createElement('mark');
      mark.className = markClass;
      mark.textContent = display.slice(start, end);
      fragment.append(mark);
      cursor = end;
    }
    fragment.append(display.slice(cursor));
    paragraph.replaceChildren(fragment);
  } else {
    paragraph.textContent = display;
  }
  captionDisplay.set(paragraph, key);
  if (follow) pane.scrollTop = pane.scrollHeight;
}

function renderPosteditCaptions(raw, revised, segments) {
  const draft = document.querySelector('#raw-text');
  const box = document.querySelector('#captions');
  let paragraph = box.querySelector('p');
  if (!paragraph || box.children.length !== 1) {
    paragraph = document.createElement('p');
    box.replaceChildren(paragraph);
  }
  const [removed, added] = captionChangeRanges(box, segments, raw, revised);
  paintPosteditCaption(draft, draft.parentElement, raw, removed, 'caption-edit-removed');
  paintPosteditCaption(paragraph, box, revised, added, 'caption-edit-added');
}
