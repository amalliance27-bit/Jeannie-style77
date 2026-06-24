import React from 'react';
import { Link } from 'react-router-dom';
import { useApp } from '@/contexts/AppContext';

export default function Footer() {
  const { t } = useApp();
  return (
    <footer className="mt-32 bg-foreground text-background" data-testid="site-footer">
      <div className="max-w-7xl mx-auto px-6 md:px-10 py-20 grid grid-cols-2 md:grid-cols-4 gap-12">
        <div className="col-span-2 md:col-span-1">
          <div className="font-display text-2xl tracking-[0.25em]">JJBSTYLISH</div>
          <p className="mt-6 text-sm text-background/70 font-light leading-relaxed max-w-xs">{t('footer.tag')}</p>
        </div>
        <div>
          <div className="overline text-background/60 mb-4">Shop</div>
          <ul className="space-y-3 text-sm font-light">
            <li><Link to="/shop?category=Women" className="link-underline">{t('nav.women')}</Link></li>
            <li><Link to="/shop?category=Handbags" className="link-underline">{t('nav.handbags')}</Link></li>
            <li><Link to="/shop?category=Watches" className="link-underline">{t('nav.watches')}</Link></li>
            <li><Link to="/shop?category=Jewelry" className="link-underline">{t('nav.jewelry')}</Link></li>
          </ul>
        </div>
        <div>
          <div className="overline text-background/60 mb-4">Discover</div>
          <ul className="space-y-3 text-sm font-light">
            <li><Link to="/designers" className="link-underline">{t('nav.designers')}</Link></li>
            <li><Link to="/editorial" className="link-underline">{t('nav.editorial')}</Link></li>
            <li><Link to="/sell" className="link-underline">{t('nav.sell')}</Link></li>
            <li><Link to="/about" className="link-underline">{t('nav.about')}</Link></li>
          </ul>
        </div>
        <div>
          <div className="overline text-background/60 mb-4">Service</div>
          <ul className="space-y-3 text-sm font-light">
            <li><Link to="/about#authentication" className="link-underline">Authentication</Link></li>
            <li><Link to="/about#shipping" className="link-underline">Shipping & Returns</Link></li>
            <li><Link to="/about#contact" className="link-underline">Contact</Link></li>
            <li><Link to="/about#faq" className="link-underline">FAQ</Link></li>
          </ul>
        </div>
      </div>
      <div className="border-t border-background/10">
        <div className="max-w-7xl mx-auto px-6 md:px-10 py-6 flex flex-col md:flex-row justify-between gap-4 overline text-background/50">
          <span>© 2026 JJBSTYLISH — All Rights Reserved</span>
          <span>Authenticated · Curated · Coveted</span>
        </div>
      </div>
    </footer>
  );
}
