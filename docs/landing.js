// Демо работает без сети и не обращается к модели.
const star = document.querySelector('#star');
const suggestion = document.querySelector('#suggestion');
const replies = [suggestion.textContent, 'ага, заварю нам чай', 'конечно! чай или кофе?'];
let reply = 0;
star.hidden = false;
document.querySelector('.try').hidden = false;
star.addEventListener('click', () => {
  reply = (reply + 1) % replies.length;
  suggestion.textContent = replies[reply];
  suggestion.classList.add('changed');
});
suggestion.addEventListener('animationend', () => suggestion.classList.remove('changed'));

const photo = document.querySelector('#photo');
const qr = document.querySelector('#qr-dialog');
const links = [...document.querySelectorAll('.shot')];
if (typeof photo.showModal === 'function') {
  const openQR = document.querySelector('.qr-open');
  openQR.hidden = false;
  openQR.addEventListener('click', () => qr.showModal());
  links.forEach(link => {
    link.setAttribute('aria-haspopup', 'dialog');
    link.addEventListener('click', event => {
      if (event.ctrlKey || event.shiftKey || event.metaKey || event.altKey) return;
      event.preventDefault();
      const image = photo.querySelector('img');
      image.alt = link.querySelector('img').alt;
      image.src = link.href;
      photo.showModal();
    });
  });
  for (const dialog of [photo, qr]) {
    dialog.addEventListener('click', event => {
      if (event.target !== dialog) return;
      const rect = dialog.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right ||
          event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
    });
  }
}

// Отслеживаем ближайший к центру слайд и после свайпа, и после поворота телефона.
const gallery = document.querySelector('.shots');
const controls = document.querySelector('.arrows');
const counter = controls.querySelector('span');
const [prev, next] = controls.querySelectorAll('button');
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
let current = 0;
function updateGallery() {
  const center = gallery.scrollLeft + gallery.clientWidth / 2;
  const start = links[0].offsetLeft;
  const distances = links.map(link => Math.abs(link.offsetLeft - start + link.offsetWidth / 2 - center));
  current = distances.indexOf(Math.min(...distances));
  const value = (current + 1) + ' / ' + links.length;
  if (counter.textContent !== value) counter.textContent = value;
  prev.disabled = current === 0;
  next.disabled = current === links.length - 1;
}
function moveGallery(step) {
  const link = links[current + step];
  if (!link) return;
  const left = gallery.scrollLeft + link.getBoundingClientRect().left - gallery.getBoundingClientRect().left;
  gallery.scrollTo({ left: left - (gallery.clientWidth - link.clientWidth) / 2,
                     behavior: reduced.matches ? 'instant' : 'smooth' });
}
prev.addEventListener('click', () => moveGallery(-1));
next.addEventListener('click', () => moveGallery(1));
gallery.addEventListener('scroll', updateGallery, { passive: true });
window.addEventListener('resize', updateGallery);
controls.hidden = false;
updateGallery();
