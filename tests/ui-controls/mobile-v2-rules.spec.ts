import { expect, test } from '@playwright/test';
import { openMobileMenusFixture } from './mobile-v2-menus-fixture';

test('the rules page links active routes to their policy groups and restores the route search on back', async ({ page }) => {
  await openMobileMenusFixture(page, {
    profileRoute: {
      rules: [
        {
          condition: { type: 'domain', values: ['video.example.net', 'stream.example.net'] },
          action: { type: 'route', outbound: '流媒体' },
        },
        { condition: { type: 'domain', values: ['other.example.net'] }, action: { type: 'direct' } },
      ],
      final: { type: 'route', outbound: '流媒体' },
    },
    policyGroups: [{ tag: '流媒体', kind: 'selector', selected: 'JP-01', outbounds: [{ tag: 'JP-01', type: 'vless' }] }],
  });

  await page.getByRole('button', { name: /^规则\s*2\s*条规则/ }).click();
  const tabs = page.getByRole('group', { name: '规则视图切换' });
  await expect(tabs.getByRole('button', { name: /^分流策略/ })).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByRole('button', { name: /^流媒体/ })).toContainText('JP-01');

  await tabs.getByRole('button', { name: /^路由规则/ }).click();
  const search = page.getByRole('searchbox', { name: '搜索路由规则' });
  await search.fill('stream');
  const matchingRow = page.getByRole('button', { name: /^video\.example\.net/ });
  await expect(matchingRow).toBeVisible();
  await expect(page.getByRole('button', { name: /^other\.example\.net/ })).toHaveCount(0);
  await matchingRow.click();

  await expect(page.getByRole('heading', { name: '规则详情' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'stream.example.net' })).toBeVisible();
  await page.getByRole('button', { name: /目标策略组.*流媒体/ }).click();
  await expect(page.getByRole('heading', { name: '流媒体' })).toBeVisible();

  await page.getByRole('button', { name: '返回', exact: true }).click();
  await expect(page.getByRole('heading', { name: '规则详情' })).toBeVisible();
  await page.getByRole('button', { name: '返回', exact: true }).click();
  await expect(search).toHaveValue('stream');
  await expect(matchingRow).toBeVisible();
});
