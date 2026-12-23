import { APP_NAME, LOGO_SRC } from '../brand'

type AppBrandProps = {
  className?: string
  logoSize?: number
}

export function AppBrand({ className = 'app-brand', logoSize = 28 }: AppBrandProps) {
  return (
    <span className={className}>
      <img className="app-brand-mark" src={LOGO_SRC} alt="" width={logoSize} height={logoSize} />
      <span className="app-brand-name">{APP_NAME}</span>
    </span>
  )
}