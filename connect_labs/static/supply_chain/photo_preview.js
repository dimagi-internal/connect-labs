/*
 * The delivery photo on an update link (update_link_public.html): a button big enough for a thumb,
 * and the picture shown back before it is signed for.
 *
 * Only improves the file input the form already has. With no script the input still works, and it is
 * the same input that is posted, so nothing here can lose a photo. Loads nothing from anywhere.
 */
(function () {
  'use strict';

  // Wide enough to look sharp on a phone, small enough not to fill an old one's memory.
  var WIDTH = 1000;

  function enhance(input) {
    var picture = document.createElement('canvas');
    picture.hidden = true;
    picture.setAttribute('role', 'img');
    picture.setAttribute('aria-label', 'The photo you are sending');
    picture.setAttribute('data-photo-shown', '');
    picture.style.cssText =
      'width:100%;max-height:260px;object-fit:cover;border-radius:8px;margin-bottom:10px';

    var button = document.createElement('label');
    button.htmlFor = input.id;
    button.className =
      'inline-block px-4 py-2 rounded-md bg-brand-indigo text-white font-medium';
    button.style.cursor = 'pointer';

    // Hidden from sight, not from the keyboard or a screen reader.
    input.style.cssText =
      'position:absolute;width:1px;height:1px;opacity:0;overflow:hidden';
    input.addEventListener('focus', function () {
      button.style.outline = '2px solid #16006D';
      button.style.outlineOffset = '2px';
    });
    input.addEventListener('blur', function () {
      button.style.outline = '';
    });

    function chosen() {
      return (input.files && input.files[0]) || null;
    }

    function show() {
      var file = chosen();
      picture.hidden = true;
      button.textContent = file
        ? 'Change ' + file.name
        : 'Take or choose a photo';
      if (!file || !window.createImageBitmap) {
        return Promise.resolve();
      }
      // One this browser cannot draw keeps its name on the button, so it is still plain it was chosen.
      return window.createImageBitmap(file).then(
        function (image) {
          if (chosen() !== file) {
            return;
          }
          var scale = Math.min(1, WIDTH / image.width);
          picture.width = Math.round(image.width * scale);
          picture.height = Math.round(image.height * scale);
          picture
            .getContext('2d')
            .drawImage(image, 0, 0, picture.width, picture.height);
          picture.hidden = false;
          button.textContent = 'Change the photo';
        },
        function () {},
      );
    }

    input.parentNode.insertBefore(picture, input);
    input.parentNode.insertBefore(button, input.nextSibling);
    input.addEventListener('change', show);
    show();
  }

  document
    .querySelectorAll('input[type="file"][data-photo-preview]')
    .forEach(enhance);
})();
