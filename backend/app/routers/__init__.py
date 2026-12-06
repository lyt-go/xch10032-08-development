"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from app.routers import cross_module, pollution_workflow, resource

# 工作流语义路由必须先于通用资源路由注册：
# 它的 /api/pollution_event/{id}/... 深路径与通用动态路由不冲突，
# 但显式注册在前可保证字面量入口优先匹配。
ROUTERS = [pollution_workflow, cross_module, resource]
