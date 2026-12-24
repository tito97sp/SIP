// Keeps an open page in step with changes made from the mobile app or another
// browser: SIP draws its pages once, so without this they showed old values.
(function () {
	if (typeof stateRev === 'undefined') return; // login page
	// SIP's own pages, by address: others may do something when loaded again.
	var page = (/\/(vp|vl|vr|vo|vs|mp)?$/.exec(window.location.pathname) || [null])[0];
	if (page === null) return;
	var isView = page == '/' || page == '/vp' || page == '/vl';
	var editing = false; // unsaved input on this page: never discard it

	function warn() {
		if (jQuery('#changedElsewhere').length) return;
		var button = jQuery('<button type="button"></button>').text(reloadMsg)
			.click(function () { window.location.reload(); });
		jQuery('<div id="changedElsewhere" role="status"></div>')
			.append(jQuery('<span></span>').text(changedMsg), button).appendTo('body');
	}

	function check() {
		if (document.hidden) return;
		jQuery.getJSON('/api/rev', function (state) {
			if (!state.rev || state.rev == stateRev) return;
			if (editing) warn(); else window.location.reload();
		});
	}

	jQuery(document).ready(function () {
		// The form pages also have buttons that change values before saving.
		jQuery('.panel').on(isView ? 'input change' : 'input change click', function (e) {
			if (!jQuery(e.target).closest('#nav').length) editing = true;
		});
		setInterval(check, 3000);
		document.addEventListener('visibilitychange', check);
	});
})();
