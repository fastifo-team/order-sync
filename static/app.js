// The threads are thin: the pointer takes hold of the nearest one, the arrow keys go from one to the next.
document.querySelectorAll('.threads').forEach(function (picture) {
  var threads = Array.from(picture.querySelectorAll('.thread'));
  var tip = document.createElement('div');
  var held = null;
  var pointing = false;
  var finger = false;
  tip.className = 'tip';
  tip.setAttribute('role', 'status');

  function numbers(thread) {
    var line = thread.querySelector('line');
    var wide = picture.getBoundingClientRect().width / 100;
    return {
      x1: parseFloat(line.getAttribute('x1')) * wide, y1: parseFloat(line.getAttribute('y1')),
      x2: parseFloat(line.getAttribute('x2')) * wide, y2: parseFloat(line.getAttribute('y2'))
    };
  }

  function distance(thread, x, y) {
    var at = numbers(thread);
    var dx = at.x2 - at.x1;
    var dy = at.y2 - at.y1;
    var along = Math.max(0, Math.min(1, ((x - at.x1) * dx + (y - at.y1) * dy) / (dx * dx + dy * dy)));
    return Math.sqrt(Math.pow(x - at.x1 - along * dx, 2) + Math.pow(y - at.y1 - along * dy, 2));
  }

  function release() {
    if (held) held.classList.remove('on');
    held = null;
    tip.remove();
  }

  function hold(thread) {
    if (thread === held) return;
    release();
    held = thread;
    held.classList.add('on');
    var name = document.createElement('strong');
    name.textContent = thread.dataset.tip;
    tip.textContent = '';
    tip.append(name, thread.dataset.more);
    document.body.append(tip);
    var box = picture.getBoundingClientRect();
    var at = numbers(thread);
    var left = box.left + (at.x1 + at.x2) / 2 - tip.offsetWidth / 2;
    tip.style.left = Math.max(8, Math.min(document.documentElement.clientWidth - tip.offsetWidth - 8, left)) + 'px';
    tip.style.top = box.top + window.pageYOffset + at.y1 - tip.offsetHeight - 14 + 'px';
  }

  function nearest(event, reach) {
    var box = picture.getBoundingClientRect();
    var best = null;
    threads.forEach(function (thread) {
      var far = distance(thread, event.clientX - box.left, event.clientY - box.top);
      if (far < reach) {
        reach = far;
        best = thread;
      }
    });
    return best;
  }

  function open(thread) {
    if (thread) window.location.href = thread.dataset.href;
  }

  picture.addEventListener('pointermove', function (event) {
    if (event.pointerType === 'touch') return;
    var thread = nearest(event, 22);
    if (thread) hold(thread);
    else release();
  });
  picture.addEventListener('pointerleave', function (event) {
    if (event.pointerType !== 'touch') release();
  });
  picture.addEventListener('pointerdown', function (event) {
    pointing = true;
    finger = event.pointerType === 'touch';  // not every browser repeats it with the click
  });
  // A finger cannot point without touching: the first touch shows, the second one opens.
  picture.addEventListener('click', function (event) {
    var thread = nearest(event, finger ? 36 : 22);
    if (!finger || thread === held) open(thread);
    else if (thread) hold(thread);
    else release();
    pointing = false;
  });

  // From left to right, as they are seen.
  threads.sort(function (a, b) {
    return parseFloat(a.querySelector('line').getAttribute('x1')) - parseFloat(b.querySelector('line').getAttribute('x1'));
  });
  picture.addEventListener('focus', function () {
    if (!held && !pointing) hold(threads[threads.length - 1]);
    pointing = false;
  });
  picture.addEventListener('blur', release);
  picture.addEventListener('keydown', function (event) {
    var index = threads.indexOf(held);
    var wanted = {ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: threads.length - 1}[event.key];
    if (event.key === 'Enter') open(held);
    if (event.key === 'Escape') release();
    if (wanted === undefined) return;
    event.preventDefault();
    hold(threads[Math.max(0, Math.min(threads.length - 1, wanted))]);
  });
});
