/* Homepage: old app links (/#/reset/..., /#/shelf) still work by forwarding them to the app. */
(function () {
  "use strict";
  if (location.hash.indexOf("#/") === 0) location.replace("/app" + location.hash);
})();
