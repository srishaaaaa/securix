import { Navigate } from "react-router-dom";
import { useAuth } from "../context/AuthContext";

export function ProtectedRoute({ children, adminOnly = false, staffOnly = false, customerOnly = false }) {
  const { user, loading } = useAuth();

  if (loading) {
    return (
      <div className="flex min-h-[60vh] items-center justify-center">
        <div className="h-8 w-8 animate-spin rounded-full border-2 border-accent/25 border-t-accent" />
      </div>
    );
  }

  if (!user) return <Navigate to="/login" replace />;
  if (adminOnly && user.role !== "admin") return <Navigate to="/dashboard" replace />;

  if (staffOnly && user.role === "customer") return <Navigate to="/dashboard" replace />;
  if (customerOnly && user.role !== "customer") return <Navigate to="/fraud" replace />;

  return children;
}
