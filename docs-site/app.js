/* ============================================================
   نویدیا بات - سایت مستندات فارسی (RTL) - اسکریپت اصلی
   ============================================================ */

(function () {
  'use strict';

  /* ---- Utility Functions ---- */
  const $ = (sel, ctx = document) => ctx.querySelector(sel);
  const $$ = (sel, ctx = document) => [...ctx.querySelectorAll(sel)];
  const on = (el, evt, fn, opts) => el?.addEventListener(evt, fn, opts);
  const off = (el, evt, fn) => el?.removeEventListener(evt, fn);

  /* ---- 1. Theme Toggle (Dark/Light) with localStorage ---- */
  const themeToggle = $('#theme-toggle');
  const html = document.documentElement;
  const THEME_KEY = 'nodia-theme';

  function getInitialTheme() {
    const saved = localStorage.getItem(THEME_KEY);
    if (saved) return saved;
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  }

  function applyTheme(theme) {
    html.setAttribute('data-theme', theme);
    themeToggle.setAttribute('aria-pressed', theme === 'dark');
    localStorage.setItem(THEME_KEY, theme);
  }

  if (themeToggle) {
    applyTheme(getInitialTheme());
    themeToggle.addEventListener('click', () => {
      const newTheme = html.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
      applyTheme(newTheme);
    });
    document.addEventListener('keydown', (e) => {
      if (e.ctrlKey && e.shiftKey && e.key === 'L') {
        e.preventDefault();
        themeToggle.click();
      }
    });
  }

  /* ---- 2. Scroll Progress Bar ---- */
  const progressBar = $('#progress-bar');
  let progressRAF = null;

  function updateProgress() {
    const scrollTop = window.scrollY || document.documentElement.scrollTop;
    const scrollHeight = document.documentElement.scrollHeight - window.innerHeight;
    const progress = scrollHeight > 0 ? scrollTop / scrollHeight : 0;
    if (progressBar) {
      progressBar.style.transform = `scaleX(${progress})`;
      progressBar.setAttribute('aria-valuenow', Math.round(progress * 100));
    }
  }

  function scheduleProgress() {
    if (!progressRAF) {
      progressRAF = requestAnimationFrame(() => {
        updateProgress();
        progressRAF = null;
      });
    }
  }

  window.addEventListener('scroll', scheduleProgress, { passive: true });
  window.addEventListener('resize', scheduleProgress);

  /* ---- 3. Back to Top Button ---- */
  const backToTop = $('#back-to-top');
  if (backToTop) {
    const showThreshold = 300;
    window.addEventListener('scroll', () => {
      if (window.scrollY > showThreshold) backToTop.classList.add('visible');
      else backToTop.classList.remove('visible');
    }, { passive: true });

    backToTop.addEventListener('click', () => {
      window.scrollTo({ top: 0, behavior: 'smooth' });
    });
  }

  /* ---- 4. Mobile Sidebar Toggle ---- */
  const mobileToggle = $('#mobile-menu-toggle');
  const sidebar = $('#sidebar');
  const sidebarOverlay = $('#sidebar-overlay');

  function closeSidebar() {
    sidebar?.classList.remove('open');
    sidebarOverlay?.classList.remove('open');
    mobileToggle?.setAttribute('aria-expanded', 'false');
    document.body.style.overflow = '';
  }

  function openSidebar() {
    sidebar?.classList.add('open');
    sidebarOverlay?.classList.add('open');
    mobileToggle?.setAttribute('aria-expanded', 'true');
    document.body.style.overflow = 'hidden';
  }

  if (mobileToggle && sidebar) {
    mobileToggle.addEventListener('click', () => {
      if (sidebar.classList.contains('open')) closeSidebar();
      else openSidebar();
    });
    sidebarOverlay?.addEventListener('click', closeSidebar);
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && sidebar.classList.contains('open')) closeSidebar();
    });
    sidebar.addEventListener('click', (e) => {
      if (e.target.matches('.nav-item') && window.innerWidth <= 1024) closeSidebar();
    });
  }
})();
/* ---- 5. Fade-in Animations (IntersectionObserver) ---- */
const fadeElements = $$('.fade-in, .fade-in-up, section, .card, .callout, .command-card, .step');
const fadeObserver = new IntersectionObserver((entries) => {
  entries.forEach(entry => {
    if (entry.isIntersecting) {
      entry.target.classList.add('visible');
      fadeObserver.unobserve(entry.target);
    }
  });
}, { threshold: 0.1, rootMargin: '0px 0px -50px 0px' });
fadeElements.forEach(el => fadeObserver.observe(el));

/* ---- 6. ScrollSpy for Sidebar Navigation ---- */
const navItems = $$('.nav-item[href^="#"]');
const sections = $$('section[id]');
const spyObserver = new IntersectionObserver((entries) => {
  entries.forEach(entry => {
    if (entry.isIntersecting) {
      const id = entry.target.id;
      navItems.forEach(item => {
        item.classList.toggle('active', item.getAttribute('href') === '#' + id);
      });
    }
  });
}, { threshold: 0.4, rootMargin: '-80px 0px -60% 0px' });
sections.forEach(sec => spyObserver.observe(sec));

/* ---- 7. Smooth Scroll for Sidebar Links ---- */
navItems.forEach(item => {
  item.addEventListener('click', (e) => {
    const href = item.getAttribute('href');
    if (href.startsWith('#')) {
      e.preventDefault();
      const target = $(href);
      if (target) {
        const headerOffset = 80;
        const elementPosition = target.getBoundingClientRect().top;
        const offsetPosition = elementPosition + window.scrollY - headerOffset;
        window.scrollTo({ top: offsetPosition, behavior: 'smooth' });
        target.focus({ preventScroll: true });
      }
    }
  });
});

/* ---- 8. Copy Buttons for Code Blocks ---- */
function initCopyButtons() {
  $$('pre').forEach(pre => {
    if (pre.querySelector('.copy-btn')) return;
    const btn = document.createElement('button');
    btn.className = 'copy-btn';
    btn.setAttribute('aria-label', 'کپی کد');
    btn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg><span>کپی</span>';
    pre.appendChild(btn);
    btn.addEventListener('click', async () => {
      const code = pre.querySelector('code')?.textContent || '';
      try {
        await navigator.clipboard.writeText(code);
        btn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="20 6 9 17 4 12"/></svg><span>کپی شد</span>';
        btn.classList.add('copied');
        setTimeout(() => {
          btn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg><span>کپی</span>';
          btn.classList.remove('copied');
        }, 2000);
      } catch (err) {
        btn.innerHTML = '<span>خطا</span>';
        setTimeout(() => btn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg><span>کپی</span>', 2000);
      }
    });
  });
}

/* ---- 9. Live Search ---- */
const searchInput = $('#search-input');
const searchResults = $('#search-results');
const searchForm = $('#search-form');
let searchIndex = [];

function buildSearchIndex() {
  searchIndex = [];
  $$('section[id]').forEach(section => {
    const id = section.id;
    const title = section.querySelector('h1, h2, h3')?.textContent || id;
    const text = section.textContent || '';
    searchIndex.push({ id, title, text: text.slice(0, 500), element: section });
  });
}

function escapeHtml(str) {
  return str.replace(/[&<>"']/g, c => ({ '&': '&', '<': '<', '>': '>', '"': '"', "'": ''' }[c]));
}

function highlightMatch(text, query) {
  const escaped = escapeHtml(text);
  if (!query) return escaped;
  const regex = new RegExp(`(${query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})`, 'gi');
  return escaped.replace(regex, '<mark>$1</mark>');
}

function showSearchResults(query) {
  if (!query || query.length < 2) {
    searchResults.classList.remove('open');
    return;
  }
  const results = searchIndex
    .map(item => ({ ...item, score: (item.title.toLowerCase().includes(query.toLowerCase()) ? 10 : 0) + (item.text.toLowerCase().includes(query.toLowerCase()) ? 1 : 0) }))
    .filter(item => item.score > 0)
    .sort((a, b) => b.score - a.score)
    .slice(0, 8);
  
  if (results.length === 0) {
    searchResults.innerHTML = '<li class="search-results-empty">یافت نشد</li>';
  } else {
    searchResults.innerHTML = results.map(r => `
      <a href="#${r.id}" class="search-result-item" role="option">
        <div class="result-title">${highlightMatch(r.title, query)}</div>
        <div class="result-section">${highlightMatch(r.text.slice(0, 120), query)}…</div>
      </a>
    `).join('');
  }
  searchResults.classList.add('open');
}

function closeSearchResults() {
  searchResults.classList.remove('open');
}

if (searchInput && searchResults) {
  buildSearchIndex();
  
  searchInput.addEventListener('input', (e) => {
    showSearchResults(e.target.value.trim());
  });
  
  searchInput.addEventListener('focus', () => {
    showSearchResults(searchInput.value.trim());
  });
  
  document.addEventListener('click', (e) => {
    if (!searchForm.contains(e.target)) closeSearchResults();
  });
  
  searchInput.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      closeSearchResults();
      searchInput.blur();
    }
  });
}

/* ---- 10. Keyboard Shortcuts ---- */
document.addEventListener('keydown', (e) => {
  if (e.key === 'k' && (e.ctrlKey || e.metaKey) && !e.target.matches('input, textarea')) {
    e.preventDefault();
    searchInput?.focus();
  }
});

/* ---- Initialize ---- */
document.addEventListener('DOMContentLoaded', () => {
  initCopyButtons();
  if (typeof hljs !== 'undefined') hljs.highlightAll();
});

/* Re-init on dynamic content */
const contentObserver = new MutationObserver(() => {
  initCopyButtons();
  if (typeof hljs !== 'undefined') $$('pre code:not(.hljs)').forEach(el => hljs.highlightElement(el));
  buildSearchIndex();
});
contentObserver.observe($('.content-wrapper') || document.body, { childList: true, subtree: true });

})();
