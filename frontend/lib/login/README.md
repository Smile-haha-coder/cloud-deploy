# CloudDeploy 登录页素材

- `clouddeploy-mark.png`：从现有 `bin/icon/logo.ico` 提取的 256 × 256 PNG，保留原 Logo。
- `clouddeploy-scene.png`：通过内置 `image_gen` 工具生成的透明立体插画，云朵与琥珀色太阳呼应原 Logo；包含服务器、终端和部署方块。
- `login.css`：登录页独立样式，使用应用的主题变量。默认未登录外观为琥珀白，刷新时沿用最近的浅色外观；工作区深色主题按登录账号独立恢复。首屏 HTML 画布和启动遮罩均有暖白底色；插画底色参考用户提供的 `#F8F2E8` 色样。

素材放在 `lib/login`，现有 Web 与桌面打包规则均包含 `lib` 目录。没有引用外部图床、字体或 CDN。

## 插画最终生成提示词

使用内置 image_gen 模式，`transparent_background: true`。

Use case: stylized-concept. Asset type: a premium transparent 3D illustration for the CloudDeploy cloud infrastructure login page, not a screenshot or UI mockup. Primary subject: an elegant large sculptural ivory cloud with a small amber-yellow rising sun tucked behind its upper-right edge, inspired by a simple sunny-cloud app mark. Scene: a quiet miniature cloud deployment workspace on a low rounded-square ivory platform with a slim amber edge; one compact stack of ivory server modules on the left, a slightly tilted frosted ivory terminal panel with a simple embossed >_ symbol on the right, and a small rounded amber deployment cube in front. Soft ceramic/clay material, rounded edges, restrained soft 3D product illustration, gentle isometric camera, broad soft studio light, refined ambient occlusion, realistic soft contact shadows. Cream white #FFFEFC, warm ivory #F8F2E8, pale sand #EADCC9, sun yellow #FFC22C, caramel amber #A65300 accents, warm charcoal minimal details. Compose the objects as one coherent airy sculpture in the center, three-quarter front view; generous transparent padding around the entire silhouette, no cropping, square composition, high quality for a web hero. Keep the scene sophisticated, minimal, and friendly with good silhouettes. No words, no captions, no letters except the small terminal symbol, no watermarks, no background, no faces or mascots, no floating spheres, no random balls, no connector lines, no rings, no particles, no purple or blue. Output actual transparent alpha background.

## 动效

插画保持静止；横向波面和四个小图标只使用 transform 缓动，不使用透明度脉冲、旋转渐变或阴影闪烁。系统设置为减少动态效果时停止动画。

