<?php
/**
 * Plugin Name:       Q-VIRA Chat Widget
 * Description:       Thin loader for the Q-VIRA / Mr.Q chat widget. Loads the widget's JS/CSS, injects it into the site footer (or via the [qvira_chat] shortcode), and adds a Settings page for the backend API URL — no theme file edits needed.
 * Version:            1.0.0
 * Requires at least:  5.8
 * Requires PHP:       7.4
 * Author:             Q-VIRA
 * License:            GPL-2.0-or-later
 * Text Domain:        qvira-chat-widget
 *
 * The chat backend itself (FastAPI + LangChain + Chroma + Gemini) runs on its
 * own server -- see api.py in the QARE / Q-VIRA repo. This plugin does not
 * reimplement any of that; it only loads the widget UI and points it at the
 * backend URL configured below.
 */

if ( ! defined( 'ABSPATH' ) ) {
	exit; // No direct access.
}

define( 'QVIRA_CHAT_VERSION', '1.0.0' );
define( 'QVIRA_CHAT_OPTION', 'qvira_chat_settings' );
define( 'QVIRA_CHAT_FILE', __FILE__ );
define( 'QVIRA_CHAT_DIR', plugin_dir_path( __FILE__ ) );
define( 'QVIRA_CHAT_URL', plugin_dir_url( __FILE__ ) );

/* -----------------------------------------------------------------------
 * Settings
 * ---------------------------------------------------------------------*/

function qvira_chat_default_settings() {
	return array(
		'api_base'      => '',
		'api_key'       => '',
		'enabled'       => 1,
		'mode'          => 'footer', // 'footer' = auto-inject everywhere, 'shortcode' = only via [qvira_chat].
		'bottom_offset' => '24', // px from the bottom edge -- raise this if another floating button (back-to-top, WhatsApp, etc.) sits in the same corner.
	);
}

function qvira_chat_get_settings() {
	$saved = get_option( QVIRA_CHAT_OPTION, array() );
	return wp_parse_args( is_array( $saved ) ? $saved : array(), qvira_chat_default_settings() );
}

add_action( 'admin_menu', function () {
	add_options_page(
		'Q-VIRA Chat Widget',
		'Q-VIRA Chat',
		'manage_options',
		'qvira-chat-widget',
		'qvira_chat_render_settings_page'
	);
} );

add_action( 'admin_init', function () {
	register_setting( 'qvira_chat_settings_group', QVIRA_CHAT_OPTION, array(
		'sanitize_callback' => 'qvira_chat_sanitize_settings',
	) );

	add_settings_section( 'qvira_chat_main', '', '__return_false', 'qvira-chat-widget' );

	add_settings_field( 'api_base', 'Backend API URL', 'qvira_chat_field_api_base', 'qvira-chat-widget', 'qvira_chat_main' );
	add_settings_field( 'api_key', 'API key (optional)', 'qvira_chat_field_api_key', 'qvira-chat-widget', 'qvira_chat_main' );
	add_settings_field( 'enabled', 'Enable widget', 'qvira_chat_field_enabled', 'qvira-chat-widget', 'qvira_chat_main' );
	add_settings_field( 'mode', 'Placement', 'qvira_chat_field_mode', 'qvira-chat-widget', 'qvira_chat_main' );
	add_settings_field( 'bottom_offset', 'Distance from bottom edge (px)', 'qvira_chat_field_bottom_offset', 'qvira-chat-widget', 'qvira_chat_main' );
} );

function qvira_chat_sanitize_settings( $input ) {
	$input = is_array( $input ) ? $input : array();
	$out   = array();

	$out['api_base'] = isset( $input['api_base'] ) ? untrailingslashit( esc_url_raw( trim( $input['api_base'] ) ) ) : '';
	$out['api_key']  = isset( $input['api_key'] ) ? sanitize_text_field( trim( $input['api_key'] ) ) : '';
	$out['enabled']  = ! empty( $input['enabled'] ) ? 1 : 0;
	$out['mode']     = ( isset( $input['mode'] ) && 'shortcode' === $input['mode'] ) ? 'shortcode' : 'footer';
	$out['bottom_offset'] = isset( $input['bottom_offset'] ) ? (string) max( 0, min( 300, intval( $input['bottom_offset'] ) ) ) : '24';

	if ( $out['api_base'] && 0 !== strpos( $out['api_base'], 'https://' ) && ! in_array( wp_parse_url( $out['api_base'], PHP_URL_HOST ), array( 'localhost', '127.0.0.1' ), true ) ) {
		add_settings_error(
			QVIRA_CHAT_OPTION,
			'qvira_chat_insecure_url',
			'Warning: the backend API URL is not HTTPS. Browsers will block the widget from reaching it once the site itself is served over HTTPS.',
			'notice-warning'
		);
	}

	return $out;
}

function qvira_chat_field_api_base() {
	$s = qvira_chat_get_settings();
	printf(
		'<input type="url" name="%1$s[api_base]" value="%2$s" class="regular-text" placeholder="https://your-api.example.com">
		 <p class="description">URL of the FastAPI backend (api.py), no trailing slash. Must be reachable over HTTPS from visitors\' browsers.</p>',
		esc_attr( QVIRA_CHAT_OPTION ),
		esc_attr( $s['api_base'] )
	);
}

function qvira_chat_field_api_key() {
	$s = qvira_chat_get_settings();
	printf(
		'<input type="text" name="%1$s[api_key]" value="%2$s" class="regular-text" autocomplete="off">
		 <p class="description">Sent as an <code>X-API-Key</code> header on every request. Leave blank unless the backend checks one.</p>',
		esc_attr( QVIRA_CHAT_OPTION ),
		esc_attr( $s['api_key'] )
	);
}

function qvira_chat_field_enabled() {
	$s = qvira_chat_get_settings();
	printf(
		'<label><input type="checkbox" name="%1$s[enabled]" value="1" %2$s> Show the chat widget on the site</label>',
		esc_attr( QVIRA_CHAT_OPTION ),
		checked( $s['enabled'], 1, false )
	);
}

function qvira_chat_field_mode() {
	$s = qvira_chat_get_settings();
	?>
	<select name="<?php echo esc_attr( QVIRA_CHAT_OPTION ); ?>[mode]">
		<option value="footer" <?php selected( $s['mode'], 'footer' ); ?>>Everywhere (auto-inject in the footer)</option>
		<option value="shortcode" <?php selected( $s['mode'], 'shortcode' ); ?>>Only where I place the <code>[qvira_chat]</code> shortcode</option>
	</select>
	<?php
}

function qvira_chat_field_bottom_offset() {
	$s = qvira_chat_get_settings();
	printf(
		'<input type="number" min="0" max="300" name="%1$s[bottom_offset]" value="%2$s" class="small-text">
		 <p class="description">How far the launcher button/panel sits from the bottom edge. Raise this if another floating button (back-to-top, WhatsApp, LINE, etc.) sits in the same corner and overlaps it. Default: 24.</p>',
		esc_attr( QVIRA_CHAT_OPTION ),
		esc_attr( $s['bottom_offset'] )
	);
}

function qvira_chat_render_settings_page() {
	if ( ! current_user_can( 'manage_options' ) ) {
		return;
	}
	$s = qvira_chat_get_settings();
	?>
	<div class="wrap">
		<h1>Q-VIRA Chat Widget</h1>
		<?php settings_errors( QVIRA_CHAT_OPTION ); ?>
		<?php if ( ! $s['api_base'] ) : ?>
			<div class="notice notice-warning"><p>No backend API URL is set yet — the widget will stay hidden until you add one.</p></div>
		<?php endif; ?>
		<form action="options.php" method="post">
			<?php
			settings_fields( 'qvira_chat_settings_group' );
			do_settings_sections( 'qvira-chat-widget' );
			submit_button( 'Save Settings' );
			?>
		</form>
	</div>
	<?php
}

/* -----------------------------------------------------------------------
 * Assets
 * ---------------------------------------------------------------------*/

function qvira_chat_should_load() {
	$s = qvira_chat_get_settings();
	return $s['enabled'] && $s['api_base'];
}

add_action( 'wp_enqueue_scripts', function () {
	if ( ! qvira_chat_should_load() ) {
		return;
	}

	$s = qvira_chat_get_settings();

	// Cache-bust on the file's own last-modified time rather than the static
	// QVIRA_CHAT_VERSION constant, so a browser that already cached an older
	// widget.css/widget.js automatically fetches the new one after an update
	// instead of silently keeping stale styles/behavior until its cache expires.
	$css_path = QVIRA_CHAT_DIR . 'assets/widget.css';
	$js_path  = QVIRA_CHAT_DIR . 'assets/widget.js';
	$css_ver  = file_exists( $css_path ) ? filemtime( $css_path ) : QVIRA_CHAT_VERSION;
	$js_ver   = file_exists( $js_path ) ? filemtime( $js_path ) : QVIRA_CHAT_VERSION;

	wp_enqueue_style(
		'qvira-chat-widget-font',
		'https://fonts.googleapis.com/css2?family=Noto+Sans:ital,wght@0,400;0,500;0,700;1,400&display=swap',
		array(),
		null
	);
	wp_enqueue_style( 'qvira-chat-widget', QVIRA_CHAT_URL . 'assets/widget.css', array( 'qvira-chat-widget-font' ), $css_ver );

	// Only pin --qvira-bottom-offset when the admin has actually customized it
	// away from the default -- otherwise widget.css's own per-breakpoint
	// defaults (24px desktop, 8-16px mobile) keep applying as before.
	$offset_css = ( '24' !== $s['bottom_offset'] )
		? '--qvira-bottom-offset:' . intval( $s['bottom_offset'] ) . 'px;'
		: '';
	wp_add_inline_style(
		'qvira-chat-widget',
		'#qvira-chat-widget{--qvira-panel-bg:url(' . esc_url( QVIRA_CHAT_URL . 'assets/images/panel-bg.png' ) . ") no-repeat right bottom / cover, linear-gradient(120deg, var(--brand) 0%, var(--brand-2) 55%, var(--brand-deep) 100%);"
		. $offset_css . '}'
	);

	wp_enqueue_script( 'qvira-chat-widget', QVIRA_CHAT_URL . 'assets/widget.js', array(), $js_ver, true );
	wp_localize_script( 'qvira-chat-widget', 'QVIRA_CHAT_CONFIG', array(
		'apiBase' => $s['api_base'],
		'apiKey'  => $s['api_key'],
	) );
} );

/* -----------------------------------------------------------------------
 * Markup — the FAB + panel, ported from main.html with every id/class
 * scoped under #qvira-chat-widget (see assets/widget.css / widget.js).
 * ---------------------------------------------------------------------*/

function qvira_chat_widget_html() {
	// Shipped with the plugin so the real avatar shows immediately on page
	// load -- no flash of a placeholder icon while /config is still loading.
	// Swapped out at runtime only if the backend's /config returns a
	// different fab_logo_url / dot_logo_url (e.g. changed in the admin panel).
	$default_avatar = QVIRA_CHAT_URL . 'assets/images/default-avatar.gif';
	ob_start();
	?>
	<div id="qvira-chat-widget">
		<button class="fab" id="qvira-fab" aria-label="Open chat" aria-expanded="false">
			<img class="fab-logo" src="<?php echo esc_attr( $default_avatar ); ?>" alt="">
		</button>

		<section class="panel" id="qvira-panel" role="dialog" aria-label="Chat" aria-modal="false">

			<div class="chat-view" id="qvira-chatView">
				<div class="panel-head">
					<div class="head-actions chat-head-actions">
						<button class="head-btn" id="qvira-minimizeChat" aria-label="Minimize chat">
							<svg viewBox="0 0 24 24" fill="none" stroke-width="2" stroke-linecap="round"><path d="M6 9l6 6 6-6"/></svg>
						</button>
						<button class="head-btn" id="qvira-closeChat" aria-label="End chat">
							<svg viewBox="0 0 24 24" fill="none" stroke-width="2" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>
						</button>
					</div>
					<div class="head-row">
						<img class="head-ava-big dot-logo" src="<?php echo esc_attr( $default_avatar ); ?>" alt="">
						<div class="head-text">
							<div class="head-title">Hi, I'm Mr. Q</div>
						</div>
					</div>
				</div>

				<div class="messages" id="qvira-messages" aria-live="polite"></div>

				<div class="quick-shortcuts" id="qvira-quickShortcuts"></div>

				<div class="composer" id="qvira-composer">
					<input id="qvira-chatInput" type="text" placeholder="Type your message here." autocomplete="off" aria-label="Message">
					<button class="send-btn" id="qvira-sendBtn" aria-label="Send message">
						<svg viewBox="0 0 24 24" fill="none" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 2L11 13M22 2l-7 20-4-9-9-4 20-7z"/></svg>
					</button>
				</div>

				<div class="survey-footer" id="qvira-surveyFooter">
					<button class="submit-btn" id="qvira-submitBtn" disabled>Submit survey</button>
				</div>

				<div class="modal-overlay" id="qvira-modalOverlay" role="dialog" aria-modal="true" aria-label="End chat confirmation">
					<div class="modal">
						<h3>Are you sure you want to end this chat session?</h3>
						<button class="end" id="qvira-confirmEnd">End chat</button>
						<button class="continue" id="qvira-continueChat">Continue chatting</button>
					</div>
				</div>
			</div>
		</section>
	</div>
	<?php
	return ob_get_clean();
}

/* -----------------------------------------------------------------------
 * Output — footer injection or shortcode, per the "Placement" setting.
 * ---------------------------------------------------------------------*/

add_action( 'wp_footer', function () {
	$s = qvira_chat_get_settings();
	if ( 'footer' !== $s['mode'] || ! qvira_chat_should_load() ) {
		return;
	}
	echo qvira_chat_widget_html(); // phpcs:ignore WordPress.Security.EscapeOutput -- fixed, escaped-at-source markup.
} );

add_shortcode( 'qvira_chat', function () {
	static $printed = false;
	$s = qvira_chat_get_settings();
	// In "footer" mode the widget is already injected site-wide; ignoring the
	// shortcode there avoids ending up with two #qvira-chat-widget elements.
	if ( $printed || 'shortcode' !== $s['mode'] || ! qvira_chat_should_load() ) {
		return '';
	}
	$printed = true;
	return qvira_chat_widget_html();
} );
