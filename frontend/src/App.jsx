// App shell: routing + the auth gate. Anonymous users are sent to /login; the
// admin panel additionally requires the admin role.
import { BrowserRouter, Routes, Route, Navigate, useLocation } from "react-router-dom";
import { AuthProvider, useAuth } from "./auth/AuthContext";
import { SidebarProvider } from "./ui/sidebarState";
import Login from "./components/Login";
import Landing from "./components/Landing";
import Home from "./components/Home";
import NewDocument from "./components/NewDocument";
import ReviewScreen from "./components/ReviewScreen";
import AdminPanel from "./components/AdminPanel";

function RequireAuth({ children, adminOnly = false }) {
  const { isAuthenticated, user, loading } = useAuth();
  const location = useLocation();
  if (loading) return <p style={{ fontFamily: "system-ui", margin: "3rem" }}>Loading…</p>;
  if (!isAuthenticated) return <Navigate to="/login" replace state={{ from: location }} />;
  if (adminOnly && !user.is_admin) return <Navigate to="/" replace />;
  return children;
}

function Routed() {
  const { isAuthenticated, loading } = useAuth();
  return (
    <Routes>
      <Route
        path="/login"
        element={loading ? <p style={{ fontFamily: "system-ui", margin: "3rem" }}>Loading…</p>
          : isAuthenticated ? <Navigate to="/" replace /> : <Login />}
      />
      <Route
        path="/"
        element={loading ? <p style={{ fontFamily: "system-ui", margin: "3rem" }}>Loading…</p>
          : isAuthenticated ? <Home /> : <Landing />}
      />
      <Route path="/new" element={<RequireAuth><NewDocument /></RequireAuth>} />
      <Route path="/review" element={<RequireAuth><ReviewScreen /></RequireAuth>} />
      <Route path="/admin" element={<RequireAuth adminOnly><AdminPanel /></RequireAuth>} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

export default function App() {
  return (
    <AuthProvider>
      <SidebarProvider>
        <BrowserRouter>
          <Routed />
        </BrowserRouter>
      </SidebarProvider>
    </AuthProvider>
  );
}
