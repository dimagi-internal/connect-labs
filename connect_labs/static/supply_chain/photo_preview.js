/*
 * The delivery photo on an update link (update_link_public.html): a button big enough for a thumb,
 * and the picture shown back before it is signed for.
 *
 * Only improves the file input the form already has. With no script the input still works, and it is
 * the same input that is posted, so nothing here can lose a photo. Loads nothing from anywhere.
 */
(function () {
  'use strict';

  function enhance(input) {
    var url = null;
    var picture = document.createElement('img');
    picture.alt = 'The photo you are sending';
    picture.hidden = true;
    picture.setAttribute('data-photo-shown', '');
    picture.style.cssText =
      'width:100%;max-height:260px;object-fit:cover;border-radius:8px;margin-bottom:10px';

    var button = document.createElement('label');
    button.htmlFor = input.id;
    button.className =
      'inline-block px-4 py-2 rounded-md bg-brand-indigo text-white font-medium';
    button.style.cursor = 'pointer';
    button.textContent = 'Take or choose a photo';

    // Hidden from sight, not from the keyboard or a screen reader.
    input.style.cssText =
      'position:absolute;width:1px;height:1px;opacity:0;overflow:hidden';
    input.addEventListener('focus', function () {
      button.style.outline = '2px solid currentColor';
      button.style.outlineOffset = '2px';
    });
    input.addEventListener('blur', function () {
      button.style.outline = '';
    });

    function show() {
      if (url) {
        URL.revokeObjectURL(url);
        url = null;
      }
      var file = input.files && input.files[0];
      picture.hidden = !file;
      button.textContent = file ? 'Change the photo' : 'Take or choose a photo';
      if (file) {
        url = URL.createObjectURL(file);
        picture.src = url;
      } else {
        picture.removeAttribute('src');
      }
    }

    // A file this browser cannot draw: name it, so it is still plain that one was chosen.
    picture.addEventListener('error', function () {
      if (input.files && input.files[0]) {
        picture.hidden = true;
        button.textContent = 'Change ' + input.files[0].name;
      }
    });

    input.parentNode.insertBefore(picture, input);
    input.parentNode.insertBefore(button, input.nextSibling);
    input.addEventListener('change', show);
    show();
  }

  document
    .querySelectorAll('input[type="file"][data-photo-preview]')
    .forEach(enhance);
})();
