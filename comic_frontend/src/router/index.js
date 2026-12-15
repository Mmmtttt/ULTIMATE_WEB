import { createRouter, createWebHistory } from 'vue-router'
import { showFailToast } from 'vant'
import { setDocumentTitle } from '@/runtime/browser'
import MainLayout from '@/layouts/MainLayout.vue'
import { useModeStore } from '@/stores/mode'
import { useAuthStore } from '@/stores/auth'

const routes = [
  {
    path: '/login',
    name: 'Login',
    component: () => import('@/views/Login.vue'),
    meta: { title: '登录', requiresAuth: false }
  },
  {
    path: '/',
    component: MainLayout,
    redirect: '/library',
    children: [
      {
        path: 'library',
        name: 'Library',
        component: () => import('@/views/library/Library.vue'),
        meta: { title: '本地库' }
      },
      {
        path: 'preview',
        name: 'Preview',
        component: () => import('@/views/preview/Preview.vue'),
        meta: { title: '预览库' }
      },
      {
        path: 'random-feed',
        name: 'RandomFeed',
        component: () => import('@/views/RandomFeed.vue'),
        meta: { title: '随机流' }
      },
      {
        path: 'teledrive-import',
        name: 'TeleDriveImport',
        component: () => import('@/views/TeleDriveImport.vue'),
        meta: { title: 'TeleDrive' }
      },
      {
        path: 'subscribe',
        name: 'Subscribe',
        component: () => import('@/views/subscribe/SubscriptionList.vue'),
        meta: { title: '订阅' }
      },
      {
        path: 'mine',
        name: 'Mine',
        component: () => import('@/views/Mine.vue'),
        meta: { title: '管理' }
      },
      // 管理二级页面 —— 保持在主布局内，保持侧边栏 / tabbar
      {
        path: 'tags',
        name: 'TagManage',
        component: () => import('@/views/TagManage.vue'),
        meta: { title: '标签管理' }
      },
      {
        path: 'video-tags',
        name: 'VideoTagManage',
        component: () => import('@/views/VideoTagManage.vue'),
        meta: { title: '视频标签管理' }
      },
      {
        path: 'tag/:id',
        name: 'TagDetail',
        component: () => import('@/views/TagDetail.vue'),
        meta: { title: '标签详情' }
      },
      {
        path: 'video-tag/:id',
        name: 'VideoTagDetail',
        component: () => import('@/views/VideoTagDetail.vue'),
        meta: { title: '视频标签详情' }
      },
      {
        path: 'lists',
        name: 'ListManage',
        component: () => import('@/views/ListManage.vue'),
        meta: { title: '清单管理' }
      },
      {
        path: 'history',
        name: 'ReadingHistory',
        component: () => import('@/views/ReadingHistory.vue'),
        meta: { title: '阅读记录' }
      },
      {
        path: 'list/:id',
        name: 'ListDetail',
        component: () => import('@/views/ListDetail.vue'),
        meta: { title: '清单详情' }
      },
      {
        path: 'config',
        name: 'SystemConfig',
        component: () => import('@/views/SystemConfig.vue'),
        meta: { title: '系统设置' }
      },
      {
        path: 'config/third-party',
        name: 'ThirdPartyConfig',
        component: () => import('@/views/ThirdPartyConfig.vue'),
        meta: { title: '第三方平台配置', requiresNormalSpace: true }
      },
      {
        path: 'config/third-party/:pluginKey',
        name: 'ThirdPartyPluginConfig',
        component: () => import('@/views/ThirdPartyPluginConfig.vue'),
        meta: { title: '插件配置', requiresNormalSpace: true }
      },
      {
        path: 'sync',
        name: 'SyncCenter',
        component: () => import('@/views/SyncCenter.vue'),
        meta: { title: '数据同步' }
      },
      {
        path: 'trash',
        name: 'Trash',
        component: () => import('@/views/Trash.vue'),
        meta: { title: '回收站' }
      },
      {
        path: 'import-tasks',
        name: 'ImportTasks',
        component: () => import('@/views/ImportTasks.vue'),
        meta: { title: '任务中心' }
      },
      {
        path: 'import',
        name: 'ImportCenter',
        component: () => import('@/views/ImportCenter.vue'),
        meta: { title: '导入' }
      },
      {
        path: 'download-tasks',
        name: 'DownloadTasks',
        // 下载任务已并入任务中心，旧入口/深链统一跳过去
        redirect: { name: 'ImportTasks' },
        meta: { title: '任务中心', requiresNormalSpace: true }
      },
      {
        path: 'comic-local-import',
        name: 'ComicLocalImport',
        component: () => import('@/views/ComicLocalImport.vue'),
        meta: { title: '本地漫画导入' }
      },
      {
        path: 'video-local-import',
        name: 'VideoLocalImport',
        component: () => import('@/views/VideoLocalImport.vue'),
        meta: { title: '本地视频导入' }
      },
      {
        path: 'storage',
        name: 'StorageManage',
        component: () => import('@/views/StorageManage.vue'),
        meta: { title: '存储管理' }
      },
      {
        path: 'organize',
        name: 'OrganizePage',
        component: () => import('@/views/OrganizePage.vue'),
        meta: { title: '数据库整理' }
      },
      {
        path: 'ai',
        name: 'AiFeatures',
        component: () => import('@/views/AiFeatures.vue'),
        meta: { title: 'AI 功能' }
      },
      {
        path: 'search',
        name: 'GlobalSearch',
        component: () => import('@/views/search/GlobalSearch.vue'),
        meta: { title: '全网搜索' }
      },
      // 详情 / 阅读器 —— 保持在主布局内
      {
        path: 'comic/:id',
        name: 'ComicDetail',
        component: () => import('@/views/ComicDetail.vue'),
        meta: { title: '漫画详情' }
      },
      {
        path: 'video/:id',
        name: 'VideoDetail',
        component: () => import('@/views/VideoDetail.vue'),
        meta: { title: '视频详情' }
      },
      {
        path: 'reader/:id',
        name: 'ComicReader',
        component: () => import('@/views/ComicReader.vue'),
        meta: { title: '漫画阅读' }
      },
      {
        path: 'recommendation/:id',
        name: 'RecommendationDetail',
        component: () => import('@/views/RecommendationDetail.vue'),
        meta: { title: '推荐详情' }
      },
      {
        path: 'recommendation-reader/:id',
        name: 'RecommendationReader',
        component: () => import('@/views/RecommendationReader.vue'),
        meta: { title: '推荐阅读' }
      },
      {
        path: 'video-recommendation/:id',
        name: 'VideoRecommendationDetail',
        component: () => import('@/views/VideoRecommendationDetail.vue'),
        meta: { title: '视频推荐详情' }
      },
      {
        path: 'creator/:name',
        name: 'CreatorDetail',
        component: () => import('@/views/subscribe/CreatorDetail.vue'),
        meta: { title: '创作者详情' }
      },
      {
        path: 'video-tag-search',
        name: 'VideoTagSearch',
        component: () => import('@/views/search/VideoTagSearch.vue'),
        meta: { title: '平台标签搜索' }
      }
    ]
  }
]

const router = createRouter({
  history: createWebHistory(),
  routes,
  // 切页时滚动位置原本没人管，浏览器会把旧位置夹到新页面高度内，安卓上就是
  // 「切换时上下跳一下」。统一处理：后退/前进恢复原位置，其余一律回顶部。
  scrollBehavior(to, from, savedPosition) {
    if (savedPosition) {
      return savedPosition
    }
    if (to.hash) {
      return { el: to.hash, behavior: 'smooth' }
    }
    return { top: 0, left: 0 }
  }
})

// 路由守卫：更新页面标题 + 认证检查
let authChecked = false

router.beforeEach(async (to, from, next) => {
  if (to.meta.title) {
    setDocumentTitle(`${to.meta.title} - Ultimate`)
  }

  const authStore = useAuthStore()

  // 首次进入时检查认证状态
  if (!authChecked) {
    try {
      await authStore.checkStatus()
      authChecked = true
    } catch (e) {
      // 未确认认证状态前禁止进入业务页，避免启动慢时绕过登录。
      authChecked = true
      // 就绪门等待超时后只保留这一条明确提示，替代启动期连续的连接失败弹窗。
      showFailToast('后端服务暂不可用，请稍后重试')
    }
  }

  if (authStore.authStatusError) {
    if (to.name !== 'Login') {
      next({
        name: 'Login',
        query: { redirect: to.fullPath }
      })
    } else {
      next()
    }
    return
  }

  // 未启用认证 → 直接通过
  if (!authStore.enabled) {
    next()
    return
  }

  // 登录页：如果已经登录过（无论成功失败），跳转到首页
  if (to.name === 'Login') {
    if (authStore.hasAttemptedLogin) {
      next('/library')
      return
    }
    next()
    return
  }

  // 其他页面：如果还没登录过，跳转到登录页
  if (!authStore.hasAttemptedLogin) {
    next({
      name: 'Login',
      query: { redirect: to.fullPath }
    })
    return
  }

  if (to.meta.requiresNormalSpace && authStore.enabled && authStore.mode !== 'normal') {
    next('/library')
    return
  }

  // 已经登录过（无论成功失败）→ 允许访问
  // 成功 → normal 模式，失败 → private 模式（隐私保护）
  next()
})

export default router
