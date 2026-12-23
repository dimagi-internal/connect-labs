/* A call's area answers (templates/solicitations/area_answers.html): shade the shared map
 * by how many organisations could work in each place, or by need. */
(function (global) {
  'use strict';

  // Show one layer of the map and its legend, hide the other.
  function shade(doc, picker, value) {
    ['ready', 'need'].forEach((id) => {
      if (picker) picker.setLayerVisible(id, id === value);
      const legend = doc.querySelector(`[data-aa-legend="${id}"]`);
      if (legend) legend.hidden = id !== value;
    });
  }

  function start() {
    document.querySelectorAll('input[name="aa-shade"]').forEach((radio) => {
      radio.addEventListener('change', () => {
        const picker = global.AreaPicker && global.AreaPicker.maps.answers;
        shade(document, picker, radio.value);
      });
    });
  }

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading')
      document.addEventListener('DOMContentLoaded', start);
    else start();
  }
  if (typeof module !== 'undefined' && module.exports)
    module.exports = { shade };
})(typeof window !== 'undefined' ? window : globalThis);
