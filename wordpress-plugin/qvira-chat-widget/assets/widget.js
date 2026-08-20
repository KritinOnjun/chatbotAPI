/**
 * Q-VIRA / Mr.Q chat widget behaviour.
 * Ported from main.html. Reads its backend URL from window.QVIRA_CHAT_CONFIG,
 * which the qvira-chat-widget.php plugin localizes from the Settings page
 * instead of a hardcoded API_BASE.
 */
(function () {
  function init() {
    var root = document.getElementById('qvira-chat-widget');
    if (!root) return;

    var cfg = window.QVIRA_CHAT_CONFIG || {};

    // ------------------------------------------------------------------
    // §1 · CONFIG — backend connection
    // ------------------------------------------------------------------
    var API_BASE    = (cfg.apiBase || '').replace(/\/+$/, '');
    var API_KEY      = cfg.apiKey || '';
    var USE_BACKEND  = !!API_BASE;

    function authHeaders(extra) {
      var headers = Object.assign({}, extra || {});
      if (API_KEY) headers['X-API-Key'] = API_KEY;
      return headers;
    }

    // Uploaded icons/pictures come back from the admin panel as "/uploads/..."
    // (relative to the API server, not this page's own origin), so they need
    // API_BASE stitched on to actually resolve. Plain external URLs are left
    // untouched.
    function resolveMediaUrl(url) {
      return (typeof url === 'string' && url.indexOf('/uploads/') === 0) ? (API_BASE + url) : url;
    }

    // ------------------------------------------------------------------
    // §2 · ELEMENT REFERENCES
    // ------------------------------------------------------------------
    var fab          = root.querySelector('#qvira-fab');
    var panel        = root.querySelector('#qvira-panel');
    var chatView     = root.querySelector('#qvira-chatView');
    var closeChat    = root.querySelector('#qvira-closeChat');
    var minimizeChat = root.querySelector('#qvira-minimizeChat');
    var messages     = root.querySelector('#qvira-messages');
    var input        = root.querySelector('#qvira-chatInput');
    var sendBtn      = root.querySelector('#qvira-sendBtn');
    var composer     = root.querySelector('#qvira-composer');
    var quickShortcuts = root.querySelector('#qvira-quickShortcuts');
    var surveyFooter = root.querySelector('#qvira-surveyFooter');
    var submitBtn    = root.querySelector('#qvira-submitBtn');
    var modalOverlay = root.querySelector('#qvira-modalOverlay');
    var confirmEnd   = root.querySelector('#qvira-confirmEnd');
    var continueChat = root.querySelector('#qvira-continueChat');

    if (!fab || !panel) return;

    // ------------------------------------------------------------------
    // §2b · MEMBERSHIP CARD LIGHTBOX
    // ------------------------------------------------------------------
    // Not shipped in the PHP markup -- built once here and appended as a
    // direct child of `root`, a SIBLING of .panel rather than nested inside
    // it. .panel has its own `transform`, which turns any position:fixed
    // descendant into one scoped to the panel's own box instead of the real
    // viewport; staying a sibling avoids that while still inheriting
    // #qvira-chat-widget's CSS variables (var(--brand) etc.).
    var lightbox = document.createElement('div');
    lightbox.className = 'qvira-lightbox';
    lightbox.setAttribute('role', 'dialog');
    lightbox.setAttribute('aria-modal', 'true');
    lightbox.innerHTML =
      '<button class="lightbox-close" aria-label="Close">' +
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>' +
      '</button>' +
      '<div class="lightbox-content">' +
        '<div class="lightbox-columns">' +
          '<div class="lightbox-media"><img class="lightbox-image" alt=""></div>' +
          '<div class="lightbox-info">' +
            '<div class="lightbox-heading"></div>' +
            '<ul class="lightbox-benefits"></ul>' +
            '<div class="lightbox-note"></div>' +
          '</div>' +
        '</div>' +
        '<a class="lightbox-cta" target="_blank" rel="noopener noreferrer"></a>' +
      '</div>';
    root.appendChild(lightbox);

    function findMembershipCard(url) {
      for (var i = 0; i < MEMBERSHIP_CARDS.length; i++) {
        if (MEMBERSHIP_CARDS[i].image === url) return MEMBERSHIP_CARDS[i];
      }
      return null;
    }
    // Marks an <img> as clickable when its raw (pre-resolveMediaUrl) URL
    // matches a membership card -- the actual click is handled by a single
    // delegated listener in §6 (via the .has-card class + data-card-image),
    // not here, so it still works on images restored from messages.innerHTML
    // on a same-tab navigation.
    function wireCardImage(img, rawUrl) {
      if (!findMembershipCard(rawUrl)) return;
      img.classList.add('has-card');
      img.dataset.cardImage = rawUrl;
    }
    function openMembershipLightbox(card) {
      lightbox.querySelector('.lightbox-heading').textContent = card.heading || '';
      var ul = lightbox.querySelector('.lightbox-benefits');
      ul.innerHTML = '';
      (card.benefits || []).forEach(function (b) {
        var li = document.createElement('li');
        li.textContent = b;
        ul.appendChild(li);
      });
      lightbox.querySelector('.lightbox-note').textContent = card.note || '';
      lightbox.querySelector('.lightbox-image').src = resolveMediaUrl(card.image);
      var cta = lightbox.querySelector('.lightbox-cta');
      cta.textContent = card.cta_label || 'สมัครเลย';
      cta.href = card.cta_url || '#';
      cta.style.display = card.cta_url ? 'inline-block' : 'none';
      lightbox.classList.add('show');
    }
    function closeMembershipLightbox() {
      lightbox.classList.remove('show');
    }
    lightbox.querySelector('.lightbox-close').addEventListener('click', closeMembershipLightbox);
    lightbox.addEventListener('click', function (e) {
      if (e.target === lightbox) closeMembershipLightbox();
    });

    // Must be assigned before the loadPersistedState() call below runs --
    // it's a `var` initializer, which only hoists the declaration, not the
    // assignment, so this can't stay down with the other persistState()/
    // loadPersistedState()/clearPersistedState() helpers (§4) without
    // loadPersistedState() reading it as still-undefined on its very first
    // call here and silently looking up the wrong storage key.
    var STORAGE_KEY = 'qviraChatState';

    // ------------------------------------------------------------------
    // §3 · STATE
    // ------------------------------------------------------------------
    // Same-tab navigation (e.g. clicking a product card) unloads this page
    // and boots a fresh widget instance on the landing page via wp_footer --
    // restore whatever was saved just before that unload so the
    // conversation and session_id survive the trip. See persistState()/
    // loadPersistedState() below.
    var saved    = loadPersistedState();
    var hasSaved = !!(saved && saved.sessionId);

    var chatStarted = hasSaved ? !!saved.chatStarted : false;
    var greeted     = hasSaved ? !!saved.greeted : false;
    var ended       = hasSaved ? !!saved.ended : false;
    var rating      = hasSaved ? (saved.rating || 0) : 0;
    var sessionId   = hasSaved ? saved.sessionId : null;
    var awaiting    = false;

    var TOPICS = [];
    var GREETING_LINES = [
      { type: 'text', content: 'Hi! How can I help you today?' }
    ];
    // Shortcut buttons shown above the composer -- kept separate from TOPICS
    // since this is a distinct entry point, not a topic chip itself. Each
    // shortcut owns its own `brands` list (so "review" and "products" can
    // show different videos for the same brand instead of sharing one pool).
    var QUICK_SHORTCUTS = [
      { label: 'review', brands: [] },
      { label: 'products', brands: [] }
    ];
    // Full-page lightboxes matched by image URL -- any chip image (or single
    // bot image) whose raw URL matches a card's `image` becomes clickable.
    // Not tied to any one topic; see findMembershipCard()/wireCardImage().
    var MEMBERSHIP_CARDS = [];

    if (hasSaved) {
      messages.innerHTML = saved.messagesHTML || '';
      composer.style.display = saved.composerHidden ? 'none' : 'flex';
      if (quickShortcuts) quickShortcuts.style.display = saved.composerHidden ? 'none' : 'flex';
      if (saved.surveyShown) surveyFooter.classList.add('show');
      setCloseIcon(ended);
      if (messages.querySelector('#qvira-stars')) wireStars();
    }

    var configReady = USE_BACKEND
      ? fetch(API_BASE + '/config', { headers: authHeaders() }).then(function (r) { return r.ok ? r.json() : null; }).then(function (c) {
          if (c && Array.isArray(c.topics) && c.topics.length) {
            TOPICS = c.topics.map(function (t) { return typeof t === 'string' ? { label: t, answer: '' } : t; });
          }
          if (c && Array.isArray(c.greeting_lines) && c.greeting_lines.length) GREETING_LINES = c.greeting_lines;
          if (c && c.fab_logo_url) {
            var fabUrl = resolveMediaUrl(c.fab_logo_url);
            root.querySelectorAll('.fab-logo').forEach(function (img) { img.src = fabUrl; });
          }
          if (c && c.dot_logo_url) {
            var dotUrl = resolveMediaUrl(c.dot_logo_url);
            root.querySelectorAll('.dot-logo').forEach(function (img) { img.src = dotUrl; });
          }
          if (c && c.chip_color) {
            root.style.setProperty('--chip', c.chip_color);
          }
          if (c && c.chip_text_color) {
            root.style.setProperty('--chip-text', c.chip_text_color);
          }
          if (c && Array.isArray(c.quick_shortcuts) && c.quick_shortcuts.length) QUICK_SHORTCUTS = c.quick_shortcuts;
          addQuickShortcuts(QUICK_SHORTCUTS);
          if (c && Array.isArray(c.membership_cards)) MEMBERSHIP_CARDS = c.membership_cards;
        }).catch(function () {})
      : Promise.resolve();

    // ------------------------------------------------------------------
    // §4 · SESSION / BACKEND HELPERS
    // ------------------------------------------------------------------
    function newSession() {
      sessionId = (window.crypto && crypto.randomUUID)
        ? crypto.randomUUID()
        : 'sess-' + Date.now() + '-' + Math.floor(Math.random() * 1e6);
    }
    function resetBackend() {
      if (!USE_BACKEND || !sessionId) return;
      fetch(API_BASE + '/reset', {
        method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ session_id: sessionId })
      }).catch(function () {});
    }
    function escapeHtml(s) {
      return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    }
    function formatBotReply(raw) {
      var text = escapeHtml(raw || '')
        .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
        .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
      var lines = text.split('\n');
      var segments = [];
      var currentList = null;
      lines.forEach(function (line) {
        var bullet = line.match(/^\s*[*-]\s+(.+)/);
        if (bullet) {
          if (!currentList) { currentList = []; segments.push({ type: 'list', items: currentList }); }
          currentList.push(bullet[1]);
        } else {
          currentList = null;
          if (line.trim() !== '') segments.push({ type: 'text', content: line });
        }
      });
      return segments.map(function (seg) {
        return seg.type === 'list'
          ? '<ul>' + seg.items.map(function (it) { return '<li>' + it + '</li>'; }).join('') + '</ul>'
          : seg.content;
      }).join('<br>').replace(/<br>(<ul>)/g, '$1').replace(/(<\/ul>)<br>/g, '$1');
    }

    // Snapshot of the live conversation, kept up to date on every message/
    // state change (see the persistState() calls throughout) so that
    // navigating anywhere else on this site picks the same conversation back
    // up instead of starting over. Kept in localStorage (not sessionStorage)
    // so it survives across tabs and even closing/reopening the browser --
    // it only goes away when clearPersistedState() runs, i.e. when the user
    // explicitly ends/resets the chat, not just from browsing to another page.
    function persistState() {
      try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify({
          sessionId: sessionId,
          chatStarted: chatStarted,
          greeted: greeted,
          ended: ended,
          rating: rating,
          panelOpen: panel.classList.contains('open'),
          messagesHTML: messages.innerHTML,
          composerHidden: composer.style.display === 'none',
          surveyShown: surveyFooter.classList.contains('show')
        }));
      } catch (e) {
        // Storage unavailable (Safari private mode, quota exceeded, etc.) --
        // degrade to no persistence, but log it so this is diagnosable
        // instead of failing completely silently.
        console.error('Q-VIRA widget: could not save chat state', e);
      }
    }
    function loadPersistedState() {
      try {
        var raw = localStorage.getItem(STORAGE_KEY);
        return raw ? JSON.parse(raw) : null;
      } catch (e) {
        console.error('Q-VIRA widget: could not read saved chat state', e);
        return null;
      }
    }
    function clearPersistedState() {
      try { localStorage.removeItem(STORAGE_KEY); } catch (e) {}
    }

    // ------------------------------------------------------------------
    // §5 · PANEL OPEN / CLOSE
    // ------------------------------------------------------------------
    function openPanel() {
      panel.classList.add('open');
      fab.style.display = 'none';
      fab.setAttribute('aria-expanded', 'true');
      showChat();
      startSession();
      persistState();
    }
    function minimizePanel() {
      panel.classList.remove('open');
      fab.style.display = 'flex';
      fab.setAttribute('aria-expanded', 'false');
      modalOverlay.classList.remove('show');
      persistState();
    }
    function resetSession() {
      chatStarted = false; greeted = false; ended = false; rating = 0;
      messages.innerHTML = '';
      composer.style.display = 'flex';
      if (quickShortcuts) quickShortcuts.style.display = 'flex';
      surveyFooter.classList.remove('show');
      setCloseIcon(false);
      clearPersistedState();
    }
    function showChat() {
      chatView.classList.add('active');
      if (!ended) setTimeout(function () { input.focus(); }, 60);
      scrollDown();
    }

    // ------------------------------------------------------------------
    // §6 · EVENT WIRING
    // ------------------------------------------------------------------
    fab.addEventListener('click', openPanel);
    minimizeChat.addEventListener('click', minimizePanel);

    closeChat.addEventListener('click', function () {
      if (ended) { minimizePanel(); resetSession(); }
      else { modalOverlay.classList.add('show'); }
    });

    continueChat.addEventListener('click', function () {
      modalOverlay.classList.remove('show');
      input.focus();
    });
    confirmEnd.addEventListener('click', function () {
      modalOverlay.classList.remove('show');
      endChat();
    });

    sendBtn.addEventListener('click', send);
    input.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); send(); }
    });
    input.addEventListener('input', function () {
      sendBtn.classList.toggle('ready', input.value.trim().length > 0);
    });

    document.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape') return;
      if (lightbox.classList.contains('show')) { closeMembershipLightbox(); }
      else if (modalOverlay.classList.contains('show')) { modalOverlay.classList.remove('show'); }
      else if (panel.classList.contains('open')) { minimizePanel(); }
    });

    window.addEventListener('pagehide', persistState);
    document.addEventListener('visibilitychange', function () {
      if (document.visibilityState === 'hidden') persistState();
    });

    // Delegated for the same reason as wireCardImage()'s comment explains --
    // works on images restored from messages.innerHTML too.
    messages.addEventListener('click', function (e) {
      var img = e.target.closest('img.has-card');
      if (!img) return;
      var card = findMembershipCard(img.dataset.cardImage || '');
      if (card) openMembershipLightbox(card);
    });

    // Delegated so scroll arrows keep working even on cards restored via
    // messages.innerHTML -- innerHTML round-trips don't carry over the
    // addEventListener calls made at button-creation time in
    // addChipImages()/addProductCards().
    messages.addEventListener('click', function (e) {
      var btn = e.target.closest('.card-nav');
      if (!btn) return;
      var wrap = btn.closest('.chip-images-wrap, .product-cards-wrap, .review-videos-wrap');
      if (!wrap) return;
      var track = wrap.querySelector('.chip-images, .product-cards, .review-videos');
      if (!track) return;
      var amount = track.classList.contains('chip-images') ? 170
        : track.classList.contains('review-videos') ? 277 : 150;
      var dir = btn.classList.contains('prev') ? -1 : 1;
      track.scrollBy({ left: dir * amount, behavior: 'smooth' });
    });

    // Delegated for the same reason as the .card-nav handler above -- a
    // chip clicked before a same-tab navigation is restored from
    // messages.innerHTML on the landing page, which doesn't carry over a
    // plain addEventListener attached at creation time. The data needed to
    // reproduce the click behavior is read from the chip's own data-*
    // attributes (set in addChips()) rather than a JS closure, since those
    // attributes are what actually survive the innerHTML round-trip.
    messages.addEventListener('click', function (e) {
      var chip = e.target.closest('.chip');
      if (!chip) return;
      var label = chip.textContent;
      var answer = chip.dataset.answer || '';
      var images = JSON.parse(chip.dataset.images || '[]');
      var children = JSON.parse(chip.dataset.children || '[]');
      var videos = JSON.parse(chip.dataset.videos || '[]');
      var clean = label.replace(/^[^\w]+/, '').trim();
      addUser(clean);
      if (answer) addBot(formatBotReply(answer));
      addChipImages(images);
      addReviewVideos(videos);
      if (children.length) addChips(children);
      if (!answer && !images.length && !videos.length && !children.length) botReply(clean);
    });

    // ------------------------------------------------------------------
    // §7 · START SESSION + GREETING
    // ------------------------------------------------------------------
    function startSession() {
      if (chatStarted) return;
      chatStarted = true;
      if (!greeted) {
        greeted = true;
        newSession();
        configReady.then(function () {
          GREETING_LINES.forEach(function (line, i) {
            setTimeout(function () {
              if (line.type === 'image') addBotImage(line.content);
              else addBot(line.content);
              if (i === GREETING_LINES.length - 1) addChips(TOPICS);
            }, i * 450);
          });
        });
      }
    }

    // ------------------------------------------------------------------
    // §8 · MESSAGE RENDERING HELPERS
    // ------------------------------------------------------------------
    // Every render helper below (addBot, addUser, addProductCards, etc.)
    // already calls this at the end, so piggybacking persistState() here
    // means the conversation is saved right as it's rendered -- not just at
    // the last second on pagehide/visibilitychange, which isn't guaranteed
    // to fire in every browser/environment before a same-tab navigation
    // actually unloads the page.
    function scrollDown() {
      messages.scrollTop = messages.scrollHeight;
      persistState();
    }

    function addBot(html) {
      var el = document.createElement('div');
      el.className = 'msg bot';
      el.innerHTML = html;
      messages.appendChild(el);
      scrollDown();
    }
    function addBotImage(url) {
      var el = document.createElement('div');
      el.className = 'msg bot img-msg';
      var img = document.createElement('img');
      img.src = resolveMediaUrl(url);
      img.alt = '';
      img.loading = 'lazy';
      wireCardImage(img, url);
      el.appendChild(img);
      messages.appendChild(el);
      scrollDown();
    }
    function addUser(text) {
      var el = document.createElement('div');
      el.className = 'msg user';
      el.textContent = text;
      messages.appendChild(el);
      scrollDown();
    }
    // A topic chip's pictures, shown together in one swipeable row (same
    // nav-arrow pattern as addProductCards) instead of stacked bubbles.
    function addChipImages(images) {
      if (!images || !images.length) return;
      if (images.length === 1) { addBotImage(images[0]); return; }

      var wrap = document.createElement('div');
      wrap.className = 'chip-images-wrap';

      var track = document.createElement('div');
      track.className = 'chip-images';
      images.forEach(function (url) {
        var img = document.createElement('img');
        img.className = 'chip-image';
        img.src = resolveMediaUrl(url);
        img.alt = '';
        img.loading = 'lazy';
        wireCardImage(img, url);
        track.appendChild(img);
      });
      wrap.appendChild(track);

      var prev = document.createElement('button');
      prev.className = 'card-nav prev';
      prev.setAttribute('aria-label', 'Previous picture');
      prev.innerHTML = '<svg viewBox="0 0 24 24"><path d="M15 6l-6 6 6 6"/></svg>';

      var next = document.createElement('button');
      next.className = 'card-nav next';
      next.setAttribute('aria-label', 'More pictures');
      next.innerHTML = '<svg viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></svg>';

      wrap.appendChild(prev);
      wrap.appendChild(next);

      messages.appendChild(wrap);
      scrollDown();
    }
    // Turns a plain Facebook video/reel URL (what the admin panel accepts,
    // e.g. https://www.facebook.com/reel/123) into Facebook's own oEmbed-style
    // player URL. The raw URL only ever lands inside the `href` query
    // parameter of a fixed facebook.com src, never as markup or the iframe's
    // own src, so there's nothing to sanitize here.
    function facebookEmbedUrl(rawUrl) {
      return 'https://www.facebook.com/plugins/video.php?height=476&href='
        + encodeURIComponent(rawUrl) + '&show_text=false&width=267&t=0';
    }
    // A brand chip's review videos, shown together in one swipeable row (same
    // nav-arrow pattern as addChipImages/addProductCards).
    function addReviewVideos(videos) {
      if (!videos || !videos.length) return;

      var wrap = document.createElement('div');
      wrap.className = 'review-videos-wrap';

      var track = document.createElement('div');
      track.className = 'review-videos';
      videos.forEach(function (url) {
        var iframe = document.createElement('iframe');
        iframe.className = 'review-video';
        iframe.src = facebookEmbedUrl(url);
        iframe.width = '267';
        iframe.height = '476';
        iframe.scrolling = 'no';
        iframe.frameBorder = '0';
        iframe.loading = 'lazy';
        iframe.allowFullscreen = true;
        iframe.allow = 'autoplay; clipboard-write; encrypted-media; picture-in-picture; web-share';
        track.appendChild(iframe);
      });
      wrap.appendChild(track);

      if (videos.length > 1) {
        var prev = document.createElement('button');
        prev.className = 'card-nav prev';
        prev.setAttribute('aria-label', 'Previous video');
        prev.innerHTML = '<svg viewBox="0 0 24 24"><path d="M15 6l-6 6 6 6"/></svg>';

        var next = document.createElement('button');
        next.className = 'card-nav next';
        next.setAttribute('aria-label', 'More videos');
        next.innerHTML = '<svg viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></svg>';

        wrap.appendChild(prev);
        wrap.appendChild(next);
      }

      messages.appendChild(wrap);
      scrollDown();
    }
    // The persistent shortcut row above the composer (e.g. "review"/
    // "products") -- posts itself as a user message, then shows its own
    // brand chips (each shortcut carries its own `brands`, so "review" and
    // "products" can play different videos for the same brand name).
    // Rendered fresh into its own container (not #qvira-messages), so unlike
    // addChips() this doesn't need the data-attribute/delegation dance --
    // it's rebuilt from config on every page load, never restored from
    // messages.innerHTML.
    function addQuickShortcuts(shortcuts) {
      if (!quickShortcuts) return;
      quickShortcuts.innerHTML = '';
      (shortcuts || []).forEach(function (shortcut) {
        var b = document.createElement('button');
        b.className = 'quick-shortcut';
        b.textContent = shortcut.label;
        b.addEventListener('click', function () {
          addUser(shortcut.label);
          addChips(shortcut.brands || []);
        });
        quickShortcuts.appendChild(b);
      });
    }
    // Renders one row of chips. Recursive-shaped so a chip's own children (one
    // level only -- the backend's ChildTopicChip has no children field of its
    // own, so topic.children is always [] on a sub-chip) render as a fresh row
    // the same way. Called with TOPICS for the top-level row, and with
    // topic.children from inside a chip's own click handler for its sub-chips.
    function addChips(topics) {
      if (!topics || !topics.length) return;
      var wrap = document.createElement('div');
      wrap.className = 'chips';
      topics.forEach(function (topic) {
        var label = topic.label;
        var answer = topic.answer;
        var images = topic.images || (topic.image ? [topic.image] : []);
        var children = topic.children || [];
        var videos = topic.videos || [];
        var b = document.createElement('button');
        b.className = 'chip';
        b.textContent = label;
        if (topic.color) b.style.background = topic.color;
        if (topic.text_color) b.style.color = topic.text_color;
        // Data lives in attributes (not a closure) so the delegated click
        // handler in §6 can still read it after this chip is restored from
        // messages.innerHTML on another page -- a plain addEventListener
        // here wouldn't survive that round-trip.
        b.dataset.answer = answer || '';
        b.dataset.images = JSON.stringify(images);
        b.dataset.children = JSON.stringify(children);
        b.dataset.videos = JSON.stringify(videos);
        wrap.appendChild(b);
      });
      messages.appendChild(wrap);
      scrollDown();
    }
    function addProductCards(products) {
      if (!products || !products.length) return;

      var wrap = document.createElement('div');
      wrap.className = 'product-cards-wrap';

      var track = document.createElement('div');
      track.className = 'product-cards';

      products.forEach(function (p) {
        var a = document.createElement('a');
        a.className = 'product-card';
        a.href = p.product_url || '#';

        var img = document.createElement('img');
        img.className = 'thumb';
        img.src = p.image_url;
        img.alt = p.product_name || '';
        img.loading = 'lazy';
        a.appendChild(img);

        var info = document.createElement('div');
        info.className = 'info';
        var name = document.createElement('div');
        name.className = 'name';
        name.textContent = p.product_name || '';
        info.appendChild(name);
        if (p.price) {
          var price = document.createElement('div');
          price.className = 'price';
          price.textContent = Number(p.price).toLocaleString('th-TH') + ' THB';
          info.appendChild(price);
        }
        a.appendChild(info);

        track.appendChild(a);
      });

      wrap.appendChild(track);

      if (products.length > 1) {
        var prev = document.createElement('button');
        prev.className = 'card-nav prev';
        prev.setAttribute('aria-label', 'Previous products');
        prev.innerHTML = '<svg viewBox="0 0 24 24"><path d="M15 6l-6 6 6 6"/></svg>';

        var next = document.createElement('button');
        next.className = 'card-nav next';
        next.setAttribute('aria-label', 'More products');
        next.innerHTML = '<svg viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></svg>';

        wrap.appendChild(prev);
        wrap.appendChild(next);
      }

      messages.appendChild(wrap);
      scrollDown();
    }
    function showTyping() {
      var t = document.createElement('div');
      t.className = 'typing'; t.id = 'qvira-typing';
      t.innerHTML = '<span></span><span></span><span></span>';
      messages.appendChild(t); scrollDown();
      return t;
    }
    function removeTyping() { var t = root.querySelector('#qvira-typing'); if (t) t.remove(); }

    // ------------------------------------------------------------------
    // §9 · RESPONSE ENGINE
    // ------------------------------------------------------------------
    function botReply(userText) {
      if (!USE_BACKEND) {
        addBot('⚠️ The chat backend isn’t configured yet. Set the API URL under Settings → Q-VIRA Chat.');
        return;
      }
      if (awaiting) return;
      return apiReply(userText);
    }

    function apiReply(userText) {
      awaiting = true;
      sendBtn.classList.remove('ready');
      var t = showTyping();
      return fetch(API_BASE + '/chat', {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ session_id: sessionId, message: userText })
      }).then(function (r) {
        removeTyping();
        if (!r.ok) {
          return r.text().catch(function () { return ''; }).then(function (detail) {
            console.error('Chat API error', r.status, detail);
            addBot('⚠️ Sorry, something went wrong on the server (' + r.status + ').');
          });
        }
        return r.json().then(function (data) {
          addBot(formatBotReply(data.reply));
          addProductCards(data.sources);
        });
      }).catch(function (e) {
        removeTyping();
        console.error(e);
        addBot('⚠️ Could not reach the assistant. Is the backend running?');
      }).finally(function () {
        awaiting = false;
        if (!ended) input.focus();
      });
    }

    // ------------------------------------------------------------------
    // §10 · SEND HANDLING
    // ------------------------------------------------------------------
    function send() {
      if (awaiting) return;
      var text = input.value.trim();
      if (!text) return;
      addUser(text);
      input.value = '';
      sendBtn.classList.remove('ready');
      botReply(text);
    }

    // ------------------------------------------------------------------
    // §11 · END CHAT + FEEDBACK SURVEY
    // ------------------------------------------------------------------
    function setCloseIcon(circled) {
      if (circled) {
        closeChat.classList.add('circled');
        closeChat.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke-width="1.6" stroke-linecap="round"><circle cx="12" cy="12" r="10"/><path d="M8.5 8.5l7 7M15.5 8.5l-7 7"/></svg>';
      } else {
        closeChat.classList.remove('circled');
        closeChat.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke-width="2" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>';
      }
    }

    function endChat() {
      ended = true;
      resetBackend();
      composer.style.display = 'none';
      if (quickShortcuts) quickShortcuts.style.display = 'none';
      setCloseIcon(true);
      // Show the survey footer before scrollDown() below -- it's a block
      // element in the same flex column as .messages, so revealing it
      // shrinks .messages' viewport height. Doing that first means the
      // scroll-to-bottom math accounts for the final layout instead of one
      // that's about to shrink out from under it.
      surveyFooter.classList.add('show');

      var fb = document.createElement('div');
      fb.className = 'feedback';
      fb.innerHTML =
        '<div class="rate-label">Share your feedback.</div>' +
        '<div class="stars" id="qvira-stars">' +
          starSvg(1) + starSvg(2) + starSvg(3) + starSvg(4) + starSvg(5) +
          '<span class="count" id="qvira-stepCount">1/2</span>' +
        '</div>';
      messages.appendChild(fb);
      scrollDown();

      wireStars();
    }

    function starSvg(i) {
      return '<svg class="star" data-i="' + i + '" viewBox="0 0 24 24" aria-label="' + i + ' star">' +
        '<path d="M12 2.6l2.9 5.9 6.5.95-4.7 4.6 1.1 6.45L12 18.9l-5.8 3.05 1.1-6.45-4.7-4.6 6.5-.95z"/></svg>';
    }

    function wireStars() {
      var stars = messages.querySelectorAll('#qvira-stars .star');
      stars.forEach(function (star) {
        star.addEventListener('mouseenter', function () { paint(stars, +star.dataset.i); });
        star.addEventListener('mouseleave', function () { paint(stars, rating); });
        star.addEventListener('click', function () {
          rating = +star.dataset.i;
          paint(stars, rating);
          submitBtn.classList.add('enabled');
          submitBtn.disabled = false;
          persistState();
        });
      });
    }
    function paint(stars, n) {
      stars.forEach(function (s) { s.classList.toggle('filled', +s.dataset.i <= n); });
    }

    // Derive survey progress from the restored DOM rather than a separate
    // persisted field -- messages.innerHTML already carries the
    // comment-box markup (it's a descendant of #qvira-messages) if the
    // user had reached step 2 before navigating away. submitBtn itself
    // lives outside #qvira-messages (in #qvira-surveyFooter), so its
    // text/enabled state doesn't come along automatically and needs
    // restoring here explicitly.
    var surveyStep = (hasSaved && messages.querySelector('#qvira-commentBox')) ? 2 : 1;
    if (surveyStep === 2) submitBtn.textContent = 'Send feedback';
    if (rating > 0) { submitBtn.classList.add('enabled'); submitBtn.disabled = false; }

    submitBtn.addEventListener('click', function () {
      if (submitBtn.disabled) return;
      if (surveyStep === 1) {
        surveyStep = 2;
        var starsWrap = root.querySelector('#qvira-stars');
        if (starsWrap) {
          starsWrap.insertAdjacentHTML('afterend',
            '<div style="margin-top:14px"><div class="rate-label">Please tell us how we could improve?</div>' +
            '<textarea class="comment-box" id="qvira-commentBox" placeholder="Please tell us..."></textarea></div>');
          starsWrap.style.display = 'none';
        }
        submitBtn.textContent = 'Send feedback';
        scrollDown();
      } else {
        var commentBox = root.querySelector('#qvira-commentBox');
        sendFeedback(rating, commentBox ? commentBox.value.trim() : '');
        messages.innerHTML = '';
        surveyFooter.classList.remove('show');
        addBot('Thanks for letting us know! 😊 You can start a new conversation anytime by tapping the button.');
        clearPersistedState();
      }
    });

    function sendFeedback(ratingValue, comment) {
      if (!USE_BACKEND) return;
      fetch(API_BASE + '/feedback', {
        method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ session_id: sessionId, rating: ratingValue, comment: comment })
      }).catch(function () {});
    }

    // If the panel was open right before this page unloaded, reopen it so
    // the restored conversation is immediately visible again -- openPanel()
    // -> startSession() no-ops the greeting since chatStarted is already
    // true from the restore above.
    if (hasSaved && saved.panelOpen) {
      openPanel();
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
