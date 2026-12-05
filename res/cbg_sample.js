// ==UserScript==
// @name         cbg
// @namespace    tag:jsoneri:cbg
// @version      0.2
// @description  油猴脚本，右下角设置透明背景角色图(火狐无法用，支持验证码自动避让)
// @author       jsoneri
// @match        *://*/*
// @noframes
// @exclude      *://*.google.com/recaptcha/*
// @exclude      *://*.recaptcha.net/*
// @exclude      *://*.gstatic.com/recaptcha/*
// @exclude      *://*.hcaptcha.com/*
// @exclude      *://challenges.cloudflare.com/*
// @exclude      *://*.cloudflare.com/cdn-cgi/challenge-platform/*
// @exclude      *://*.arkoselabs.com/*
// @exclude      *://*.funcaptcha.com/*
// @exclude      *://*.awswaf.com/*
// @exclude      *://*.datadome.co/*
// @exclude      *://geo.captcha-delivery.com/*
// @exclude      *://*.perimeterx.net/*
// @exclude      *://*.px-cdn.net/*
// @exclude      *://*.px-cloud.net/*
// @exclude      *://*.humansecurity.com/*
// @exclude      *://*.kasada.io/*
// @exclude      *://*.incapsula.com/*
// @exclude      *://*.imperva.com/*
// @exclude      *://*.geetest.com/*
// @exclude      *://*.captcha.qq.com/*
// @exclude      *://turing.captcha.qcloud.com/*
// @exclude      *://turing.captcha.gtimg.com/*
// @exclude      *://cf.aliyun.com/*
// @exclude      *://*.alibaba.com/nocaptcha/*
// @exclude      *://*.alicdn.com/sd/ncpc/*
// @exclude      *://*.dun.163.com/*
// @exclude      *://*.dun.163yun.com/*
// @exclude      *://verify.snssdk.com/*
// @exclude      *://*.bytedance.com/*captcha*
// @exclude      *://wappass.baidu.com/*
// @exclude      *://*.fengkongcloud.com/*
// @exclude      *://*.tongdun.net/*
// @exclude      *://*.friendlycaptcha.com/*
// @exclude      *://*.mtcaptcha.com/*
// @exclude      *://*.keycaptcha.com/*
// @exclude      *://*.solvemedia.com/*
// @exclude      *://*.captcha.eu/*
// @grant        GM_getResourceURL
// @grant        GM_addStyle
{resource-placehold}
// ==/UserScript==

(function () {
  'use strict';

  const CONFIG = {
    width: 500,
    height: 600,
    right: -20,
    bottom: 0,
    opacity: 0.75,
    zIndex: 99, // 降低层级，避免强压常规弹窗
  };

  const STYLE_ID = 'tm-cbg-style';
  const BOX_ID = 'tm-cbg-box';
  let initialized = false;

  // 主流验证码挑战弹窗选择器（精确匹配互动挑战窗口，排除无感角标）
  const CAPTCHA_SELECTORS = [
    'iframe[src*="recaptcha/api2/bframe"]',
    'iframe[src*="recaptcha/enterprise/bframe"]',
    'iframe[src*="recaptcha.net/recaptcha/api2/bframe"]',
    'iframe[src*="hcaptcha.com"][src*="challenge"]',
    'iframe[src*="challenges.cloudflare.com"]',
    'iframe[src*="arkoselabs.com"]',
    'iframe[src*="funcaptcha.com"]',
    'iframe[src*="captcha-delivery.com"]',
    'iframe[src*="awswaf.com"]',
    '.geetest_panel',
    '.geetest_popup_box',
    '#tcaptcha_transform_dy',
    '.tcaptcha-transform',
    '.yidun_popup',
    '.yidun_modal',
    '.sm-pop',
    '.captcha_verify_container',
    '[id*="px-captcha"]',
  ].join(',');

  function getResourceNames() {
    const meta = (typeof GM_info !== 'undefined' && GM_info.scriptMetaStr) || '';
    return [...meta.matchAll(/@resource\s+(\S+)/g)].map(m => m[1]);
  }

  const IMAGELIST = getResourceNames()
    .map(name => {
      try {
        return GM_getResourceURL(name);
      } catch {
        return '';
      }
    })
    .filter(Boolean);

  function injectStyle() {
    if (document.getElementById(STYLE_ID)) return;
    GM_addStyle(`
      #${BOX_ID} {
        position: fixed !important;
        right: ${CONFIG.right}px !important;
        bottom: ${CONFIG.bottom}px !important;
        background-size: contain !important;
        background-position: center !important;
        background-repeat: no-repeat !important;
        opacity: ${CONFIG.opacity} !important;
        z-index: ${CONFIG.zIndex} !important;
        pointer-events: none !important;
        user-select: none !important;
        transition: opacity 0.2s ease !important;
      }
      #${BOX_ID}.cbg-hidden-by-captcha {
        opacity: 0 !important;
        visibility: hidden !important;
      }
    `);
  }

  function ensureBox() {
    let box = document.getElementById(BOX_ID);
    if (!box && document.body) {
      box = document.createElement('div');
      box.id = BOX_ID;
      document.body.appendChild(box);
    }
    return box;
  }

  // 判断元素是否在屏幕内真实可见
  function isElementVisible(el) {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (
      style.display === 'none' ||
      style.visibility === 'hidden' ||
      parseFloat(style.opacity) === 0
    ) {
      return false;
    }
    const rect = el.getBoundingClientRect();
    return (
      rect.width > 120 &&
      rect.height > 120 &&
      rect.bottom > 0 &&
      rect.right > 0 &&
      rect.top < window.innerHeight &&
      rect.left < window.innerWidth
    );
  }

  function setupCaptchaAvoidance(box) {
    let timer = null;
    const checkAndToggle = () => {
      const hasCaptcha = [...document.querySelectorAll(CAPTCHA_SELECTORS)].some(isElementVisible);
      box.classList.toggle('cbg-hidden-by-captcha', hasCaptcha);
    };
    const observer = new MutationObserver(() => {
      if (timer) return;
      timer = setTimeout(() => {
        timer = null;
        checkAndToggle();
      }, 250);
    });
    observer.observe(document.documentElement, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ['style', 'class', 'src'],
    });
    checkAndToggle();
  }

  // 加载图片并在单张失效时自动回退尝试其余资源
  function loadAvailableImage(box, candidates) {
    if (!candidates.length) return;
    const idx = Math.floor(Math.random() * candidates.length);
    const imgUrl = candidates[idx];
    const img = new Image();
    img.onload = function () {
      const naturalWidth = img.naturalWidth || img.width;
      const naturalHeight = img.naturalHeight || img.height;
      if (!naturalWidth || !naturalHeight) return;
      const scale = Math.min(
        CONFIG.width / naturalWidth,
        CONFIG.height / naturalHeight
      );
      box.style.width = `${Math.round(naturalWidth * scale)}px`;
      box.style.height = `${Math.round(naturalHeight * scale)}px`;
      box.style.backgroundImage = `url("${imgUrl}")`;
    };
    img.onerror = function () {
      console.warn('[cbg] 图片加载失败，尝试切换下一张:', imgUrl);
      const rest = candidates.filter((_, i) => i !== idx);
      loadAvailableImage(box, rest);
    };
    img.src = imgUrl;
  }

  function renderOnce() {
    if (initialized || !document.body || !IMAGELIST.length) return;
    initialized = true;
    injectStyle();
    const box = ensureBox();
    if (!box) return;
    setupCaptchaAvoidance(box);
    loadAvailableImage(box, IMAGELIST);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', renderOnce, { once: true });
  } else {
    renderOnce();
  }
})();
