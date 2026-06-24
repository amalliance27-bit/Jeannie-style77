import React from 'react';
import { Link } from 'react-router-dom';
import AuthenticatedBadge from './AuthenticatedBadge';

export default function ProductCard({ product, index = 0 }) {
  const img = (product.images || [])[0];
  return (
    <Link to={`/product/${product.id}`} className="group block" data-testid={`product-card-${product.id}`}>
      <div className="overflow-hidden bg-muted aspect-[4/5] relative">
        {img && <img src={img} alt={product.title} loading="lazy" className="w-full h-full object-cover ken-burns" />}
        <div className="absolute top-3 left-3"><AuthenticatedBadge /></div>
      </div>
      <div className="pt-4">
        <div className="overline text-muted-foreground">{product.designer}</div>
        <div className="mt-1 font-display text-base leading-snug line-clamp-2" data-testid={`product-title-${product.id}`}>{product.title}</div>
        <div className="mt-2 flex items-baseline gap-3">
          <span className="text-base font-medium" data-testid={`product-price-${product.id}`}>${Number(product.price).toLocaleString()}</span>
          {product.original_price && product.original_price > product.price && (
            <span className="text-xs text-muted-foreground line-through">${Number(product.original_price).toLocaleString()}</span>
          )}
        </div>
      </div>
    </Link>
  );
}
