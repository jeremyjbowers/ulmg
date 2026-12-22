from django.shortcuts import redirect
from django.urls import reverse, resolve
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseRedirect


class LoginRequiredMiddleware:
    """
    Middleware that requires a user to be authenticated to view any page.
    Exempts login/logout URLs and API endpoints that might need public access.
    """
    
    def __init__(self, get_response):
        self.get_response = get_response
        # One-time configuration and initialization.

    def __call__(self, request):
        # Code to be executed for each request before
        # the view (and later middleware) are called.
        
        # Skip authentication check for exempt URLs
        if self.is_exempt_url(request):
            response = self.get_response(request)
            return response
        
        # Check if user is authenticated
        if not request.user.is_authenticated:
            # Redirect to magic link login
            return redirect('login')
        
        response = self.get_response(request)
        return response

    def is_exempt_url(self, request):
        """
        Check if the current URL should be exempt from login requirements.
        """
        # These paths load without a login. Checked before resolve() so a
        # route the URL conf does not name still skips the login redirect.
        if (
            request.path.startswith('/static/')
            or request.path.startswith('/media/')
            or request.path.startswith('/favicon.ico')
            or request.path == '/sw.js'
            or request.path.startswith('/team-logos/')
        ):
            return True

        # Get the URL name
        try:
            url_name = resolve(request.path_info).url_name
            url_namespace = resolve(request.path_info).namespace
        except:
            return False
        
        # Always allow admin URLs for staff users (but still require authentication in admin)
        if request.path.startswith('/admin/'):
            return True
            
        # Exempt auth-related URLs
        auth_exempt_urls = [
            'login',
            'logout', 
            'magic_login_verify',
            'admin_magic_login_request',
            'admin_magic_login_verify',
        ]
        
        # Exempt specific URL names
        if url_name in auth_exempt_urls:
            return True

        # The season schedule, every team's half plan (including the computer manager) and depth chart, and the
        # season record's standings, results, leaders, run environment, team stats and usage
        # are visible to everyone in the league, logged in or not
        public_urls = [
            'league_schedule',
            'team_schedule',
            'team_game',
            'team_plan',
            'team_plan_rotation',
            'team_plan_bullpen',
            'team_plan_computer',
            'team_depth',
            'team_roster_board',
            'game_box_score',
            'league_standings',
            'team_results',
            'league_leaders',
            'league_run_environment',
            'team_stats',
            'league_usage',
            'team_usage',
        ]
        if url_name in public_urls:
            return True

        # Exempt API endpoints (may need public access for external consumers)
        if request.path.startswith('/api/'):
            return True

        # Exempt MCP Streamable HTTP (Bearer token auth handled in ASGI middleware)
        if request.path.startswith('/mcp'):
            return True
            
        return False 