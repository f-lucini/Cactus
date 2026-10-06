/**
 * The static site's documentation source: the JSON files api/docs_site.py
 * writes next to the page, read with paths relative to it, so the site works
 * from any address (https://<owner>.github.io/<repo>/ or a local preview).
 * Links to repository files open them on GitHub; images are copied alongside.
 */

import type { DocPage, DocSummary } from '../types';
import type { DocSource } from '../pages/DocsPage';
import { search, type SearchIndex } from './search';

/** data/site.json: where the repository is, when the build knew it. */
export type Site = {
  repository: string | null; // https://github.com/<owner>/<repo>
  source: string | null; // the files at the commit the site was built from: …/blob/<sha>
};

export async function load<T>(path: string): Promise<T> {
  const response = await fetch(`./data/${path}`);
  if (!response.ok) throw new Error(`Cannot load ${path}: ${response.status}`);
  return response.json() as Promise<T>;
}

function encodePath(path: string): string {
  return path.split('/').map(encodeURIComponent).join('/');
}

export function staticSource(site: Site): DocSource {
  let index: Promise<SearchIndex> | null = null;
  return {
    getDocs: () => load<DocSummary[]>('index.json'),
    getDoc: (name) => load<DocPage>(`pages/${encodeURIComponent(name)}.json`),
    // Fetched at the first search, not with the page: most readers never search.
    searchDocs: async (query) => {
      index ??= load<SearchIndex>('search.json');
      try {
        return search(await index, query);
      } catch (e) {
        index = null;
        throw e;
      }
    },
    fileHref: (path, anchor) => (site.source ? `${site.source}/${encodePath(path)}${anchor ? '#' + anchor : ''}` : null),
    imageSrc: (path) => `./${encodePath(path)}`,
  };
}
