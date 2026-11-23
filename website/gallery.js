const viewer = document.querySelector('#viewer');
const largeImage = document.querySelector('#viewer-image');
const title = document.querySelector('#viewer-title');
const closeButton = document.querySelector('#close-viewer');
let opener;

if (typeof viewer.showModal === 'function') {
  for (const link of document.querySelectorAll('a[data-preview]')) {
    link.addEventListener('click', (event) => {
      if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      opener = link;
      title.textContent = link.dataset.preview;
      largeImage.alt = link.querySelector('img').alt;
      largeImage.src = link.href;
      viewer.showModal();
    });
  }
  closeButton.addEventListener('click', () => viewer.close());
  viewer.addEventListener('click', (event) => {
    if (event.target !== viewer) return;
    const box = viewer.getBoundingClientRect();
    if (event.clientX < box.left || event.clientX > box.right ||
        event.clientY < box.top || event.clientY > box.bottom) viewer.close();
  });
  viewer.addEventListener('close', () => {
    largeImage.removeAttribute('src');
    opener?.focus({ preventScroll: true });
  });
}
